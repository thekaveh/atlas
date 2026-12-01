from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from media_ledger import (
    STATUS_COMMITTED,
    STATUS_DENIED,
    STATUS_RELEASED,
    STATUS_RESERVED,
    STATUS_SUBMITTED,
    BudgetEngine,
    BudgetExceeded,
    InMemoryLedgerStore,
    LedgerOperationCollisionError,
    MediaBudgetConfig,
    ProviderDisabled,
    UnknownCostRejected,
    _utcnow,
)


def _engine(**overrides) -> BudgetEngine:
    cfg = MediaBudgetConfig(enabled=True, store="memory", **overrides)
    return BudgetEngine(cfg, InMemoryLedgerStore())


_BUDGET_ENV = (
    "MEDIA_BUDGET_ENABLED",
    "MEDIA_BUDGET_STORE",
    "MEDIA_BUDGET_CURRENCY",
    "MEDIA_BUDGET_DEFAULT_USD",
    "MEDIA_BUDGET_CONSUMER_CAPS",
    "MEDIA_DISABLED_PROVIDERS",
    "MEDIA_BUDGET_ALLOW_UNKNOWN_COST",
    "MEDIA_BUDGET_RETENTION_DAYS",
    "DATABASE_URL",
)


def _budget_env(monkeypatch, **overrides):
    for name in _BUDGET_ENV:
        monkeypatch.delenv(name, raising=False)
    values = {
        "MEDIA_BUDGET_ENABLED": "true",
        "MEDIA_BUDGET_STORE": "memory",
        **overrides,
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("MEDIA_BUDGET_ENABLED", "tru"),
        ("MEDIA_BUDGET_STORE", "sqlite"),
        ("MEDIA_BUDGET_DEFAULT_USD", "-1"),
        ("MEDIA_BUDGET_DEFAULT_USD", "nan"),
        ("MEDIA_BUDGET_DEFAULT_USD", "not-money"),
        ("MEDIA_BUDGET_CONSUMER_CAPS", "[]"),
        ("MEDIA_BUDGET_CONSUMER_CAPS", '{"acme":true}'),
        ("MEDIA_BUDGET_CONSUMER_CAPS", '{"acme":-1}'),
        ("MEDIA_BUDGET_CONSUMER_CAPS", '{"acme":"nan"}'),
        ("MEDIA_BUDGET_ALLOW_UNKNOWN_COST", "sometimes"),
        ("MEDIA_BUDGET_RETENTION_DAYS", "0"),
        ("MEDIA_BUDGET_RETENTION_DAYS", "1.5"),
        # public.media_spend_ledger.currency is VARCHAR(8).
        ("MEDIA_BUDGET_CURRENCY", "US-DOLLAR"),
    ],
)
def test_budget_config_rejects_fail_open_values(monkeypatch, name, value):
    _budget_env(monkeypatch, **{name: value})
    with pytest.raises(ValueError, match=name):
        MediaBudgetConfig.from_env()


def test_postgres_recovery_store_requires_database_url(monkeypatch):
    _budget_env(monkeypatch, MEDIA_BUDGET_STORE="postgres")
    with pytest.raises(ValueError, match="DATABASE_URL"):
        MediaBudgetConfig.from_env()

    _budget_env(
        monkeypatch,
        MEDIA_BUDGET_ENABLED="false",
        MEDIA_BUDGET_STORE="postgres",
    )
    with pytest.raises(ValueError, match="DATABASE_URL"):
        MediaBudgetConfig.from_env()


def test_budget_config_accepts_finite_nonnegative_caps(monkeypatch):
    _budget_env(
        monkeypatch,
        MEDIA_BUDGET_DEFAULT_USD="10.5",
        MEDIA_BUDGET_CONSUMER_CAPS='{"acme":5,"acme:demo":0}',
        MEDIA_BUDGET_RETENTION_DAYS="30",
    )
    config = MediaBudgetConfig.from_env()
    assert config.default_cap_usd == 10.5
    assert config.consumer_caps == {"acme": 5.0, "acme:demo": 0.0}
    assert config.retention_days == 30


async def _reserve(engine, op_id, cost, *, consumer="acme", project="default", provider="fal", model="fal-ai/trellis", modality="image_to_3d"):
    return await engine.reserve(
        operation_id=op_id,
        consumer=consumer,
        project=project,
        provider=provider,
        model=model,
        modality=modality,
        estimated_cost_usd=cost,
        pricing_source_ts=_utcnow(),
    )


# --- disabled = pure no-op (preserves #340 behavior) ------------------------


def test_disabled_engine_is_noop():
    engine = BudgetEngine(MediaBudgetConfig(enabled=False), InMemoryLedgerStore())

    async def run():
        assert await _reserve(engine, "op-1", 0.05) is None
        await engine.attach_operation("op-1", "prov-1")
        await engine.reconcile(operation_id="prov-1", status="succeeded")
        summary = await engine.spend(consumer="acme")
        return summary

    summary = asyncio.run(run())
    assert summary["records"] == []
    assert summary["committed_usd"] == 0.0


# --- every generation records attribution + cost ----------------------------


def test_reserve_records_full_attribution():
    engine = _engine(default_cap_usd=10.0)

    async def run():
        rec = await _reserve(engine, "op-1", 0.05, consumer="rag-showcase", project="demo")
        stored = await engine.store.get("op-1")
        return rec, stored

    rec, stored = asyncio.run(run())
    assert stored.status == STATUS_RESERVED
    assert stored.consumer == "rag-showcase"
    assert stored.project == "demo"
    assert stored.provider == "fal"
    assert stored.model == "fal-ai/trellis"
    assert stored.estimated_cost_usd == 0.05
    assert stored.currency == "USD"
    assert stored.pricing_source_ts is not None


# --- lifecycle: reserve -> submit -> commit ---------------------------------


def test_reserve_attach_commit_lifecycle():
    engine = _engine(default_cap_usd=10.0)

    async def run():
        await _reserve(engine, "resv-1", 0.05)
        await engine.attach_operation("resv-1", "prov-42")
        # Re-keyed: old id gone, new id is submitted.
        assert await engine.store.get("resv-1") is None
        submitted = await engine.store.get("prov-42")
        await engine.reconcile(
            operation_id="prov-42", status="succeeded", final_cost_usd=0.05,
            artifact_refs=("https://cdn/x.glb",),
        )
        committed = await engine.store.get("prov-42")
        summary = await engine.spend(consumer="acme")
        return submitted, committed, summary

    submitted, committed, summary = asyncio.run(run())
    assert submitted.status == STATUS_SUBMITTED
    assert committed.status == STATUS_COMMITTED
    assert committed.final_cost_usd == 0.05
    assert committed.artifact_refs == ("https://cdn/x.glb",)
    assert summary["committed_usd"] == 0.05
    assert summary["reserved_usd"] == 0.0


def test_attach_rejects_existing_provider_id_and_preserves_both_rows():
    engine = _engine(default_cap_usd=10.0)

    async def run():
        await _reserve(engine, "provider-op", 0.05, consumer="tenant-a")
        await _reserve(engine, "temporary-op", 0.05, consumer="tenant-b")
        with pytest.raises(LedgerOperationCollisionError):
            await engine.attach_operation("temporary-op", "provider-op")
        return (
            await engine.store.get("provider-op"),
            await engine.store.get("temporary-op"),
        )

    existing, temporary = asyncio.run(run())
    assert existing.consumer == "tenant-a"
    assert temporary.consumer == "tenant-b"


def test_attach_validates_identity_before_rekeying_reservation():
    engine = _engine(default_cap_usd=10.0)

    async def run():
        await _reserve(engine, "temporary-op", 0.05, consumer="tenant-a")
        with pytest.raises(LedgerOperationCollisionError):
            await engine.attach_operation(
                "temporary-op", "provider-op", consumer="tenant-b"
            )
        return (
            await engine.store.get("temporary-op"),
            await engine.store.get("provider-op"),
        )

    temporary, provider = asyncio.run(run())
    assert temporary.consumer == "tenant-a"
    assert provider is None


def test_recovery_attachment_and_release_bypass_disabled_admission_toggle():
    engine = _engine(default_cap_usd=10.0)

    async def run():
        await _reserve(engine, "temporary-op", 0.05)
        engine.config.enabled = False
        await engine.attach_operation(
            "temporary-op",
            "provider-op",
            consumer="acme",
            project="default",
            provider="fal",
            model="fal-ai/trellis",
            modality="image_to_3d",
            force=True,
        )
        attached = await engine.store.get("provider-op")
        await engine.release("provider-op", force=True)
        return attached, await engine.store.get("provider-op")

    attached, released = asyncio.run(run())
    assert attached.status == STATUS_SUBMITTED
    assert released.status == STATUS_RELEASED
    assert released.reason is None


def test_clear_attach_protection_cannot_overwrite_terminal_settlement():
    engine = _engine(default_cap_usd=10.0)

    async def run():
        await _reserve(engine, "operation", 0.05)
        await engine.reconcile(operation_id="operation", status="succeeded")
        terminal = await engine.store.get("operation")
        await engine.store.update(
            replace(terminal, reason="ledger attachment pending automatic recovery")
        )
        await engine.clear_attach_protection("operation")
        return await engine.store.get("operation")

    record = asyncio.run(run())
    assert record.status == STATUS_COMMITTED
    assert record.reason == "ledger attachment pending automatic recovery"


def test_concurrent_protection_and_release_cannot_resurrect_terminal_row():
    engine = _suspending_engine()

    async def run():
        await _reserve(engine, "temporary", 0.05)
        await engine.attach_operation("temporary", "provider-op")
        await asyncio.gather(
            engine.protect_attach_ids(("provider-op",)),
            engine.release("provider-op"),
        )
        return await engine.store.get("provider-op")

    record = asyncio.run(run())
    assert record.status == STATUS_RELEASED


# --- budget cap hard-stop ---------------------------------------------------


def test_budget_cap_hard_stops_over_limit():
    engine = _engine(default_cap_usd=0.10)

    async def run():
        await _reserve(engine, "op-1", 0.05)  # ok
        with pytest.raises(BudgetExceeded):
            await _reserve(engine, "op-2", 0.08)  # 0.05 + 0.08 > 0.10
        # Denial was recorded (not silently dropped).
        denied = await engine.store.get("op-2")
        return denied

    denied = asyncio.run(run())
    assert denied.status == STATUS_DENIED
    assert "budget exceeded" in denied.reason


def test_reserve_at_exact_cap_allowed():
    engine = _engine(default_cap_usd=0.10)

    async def run():
        await _reserve(engine, "op-1", 0.06)
        await _reserve(engine, "op-2", 0.04)  # exactly hits the cap
        with pytest.raises(BudgetExceeded):
            await _reserve(engine, "op-3", 0.01)

    asyncio.run(run())


def test_project_sub_cap_is_checked_alongside_consumer_cap():
    # MEDIA_BUDGET_CONSUMER_CAPS: a "consumer:project" key is a sub-cap on that
    # project. The "consumer" key still bounds the consumer's total.
    engine = _engine(consumer_caps={"acme": 5.0, "acme:demo": 1.0})

    async def run():
        with pytest.raises(BudgetExceeded):
            await _reserve(engine, "demo-1", 2.0, project="demo")
        return await _reserve(engine, "default-1", 2.0, project="default")

    admitted = asyncio.run(run())
    assert admitted.status == STATUS_RESERVED


# --- concurrency-safe reservation at the boundary ---------------------------


class _YieldingStore(InMemoryLedgerStore):
    """Adds a real suspension point in the check→append gap so two gathered
    reserve() coroutines genuinely interleave.

    The engine's critical section reads totals() then append()s. Yielding at the
    START of append (after totals was read, before the row is stored) is exactly
    the window a missing lock would expose: without the lock both coroutines read
    stale totals and both store → both admitted; with the lock the first holds it
    across the append and the second blocks → exactly one. Plain
    InMemoryLedgerStore never awaits, so the coroutines would run sequentially
    and the test would pass even with the lock deleted (zero coverage).
    """

    async def append(self, record):
        await asyncio.sleep(0)  # yield in the check→append gap
        await super().append(record)


class _SuspendingStore(InMemoryLedgerStore):
    """Suspends after every read, as the Postgres store's round trip does.

    The plain store's get never awaits, so gathered coroutines ran one after
    the other and a race test passed with its store predicate removed.
    """

    async def get(self, operation_id):
        record = await super().get(operation_id)
        await asyncio.sleep(0)
        return record


def _suspending_engine(store=None) -> BudgetEngine:
    cfg = MediaBudgetConfig(enabled=True, store="memory", default_cap_usd=10.0)
    return BudgetEngine(cfg, store if store is not None else _SuspendingStore())


def test_reconcile_race_guard_catches_an_unconditional_settle():
    """Meta-test: with settle_if_reserved overwriting any status, the
    suspending store lets both opposite reconciliations win."""

    class _UnconditionalSettle(_SuspendingStore):
        async def settle_if_reserved(self, record):
            self._records[record.operation_id] = record
            return record

    engine = _suspending_engine(_UnconditionalSettle())

    async def run():
        await _reserve(engine, "op-race", 0.05)
        return await asyncio.gather(
            engine.reconcile(operation_id="op-race", status="succeeded", final_cost_usd=0.04),
            engine.reconcile(operation_id="op-race", status="failed"),
        )

    winners = asyncio.run(run())
    assert {winner.status for winner in winners} == {"committed", "released"}


def test_concurrent_reservations_at_boundary_admit_exactly_one():
    cfg = MediaBudgetConfig(enabled=True, store="memory", default_cap_usd=0.10)
    engine = BudgetEngine(cfg, _YieldingStore())

    async def run():
        async def attempt(op_id):
            try:
                await _reserve(engine, op_id, 0.06)
                return "ok"
            except BudgetExceeded:
                return "denied"

        results = await asyncio.gather(attempt("a"), attempt("b"))
        reserved, committed = await engine.store.totals("acme", "default")
        return results, reserved

    results, reserved = asyncio.run(run())
    # Two simultaneous 0.06 reservations against a 0.10 cap: the lock must admit
    # exactly one. (Deleting engine._lock makes this ["ok", "ok"].)
    assert sorted(results) == ["denied", "ok"]
    assert round(reserved, 6) == 0.06  # only one reservation held


def test_concurrency_guard_catches_a_broken_lock():
    """Meta-test: with the serializing lock replaced by a no-op, the yielding
    store lets BOTH boundary reservations through — proving the guard above has
    real teeth (it would fail if the lock regressed)."""
    cfg = MediaBudgetConfig(enabled=True, store="memory", default_cap_usd=0.10)
    engine = BudgetEngine(cfg, _YieldingStore())

    class _AsyncNoLock:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *a):
            return False

    # Replace the serializing async lock with a no-op.
    engine._lock = _AsyncNoLock()

    async def run():
        async def attempt(op_id):
            try:
                await _reserve(engine, op_id, 0.06)
                return "ok"
            except BudgetExceeded:
                return "denied"

        return await asyncio.gather(attempt("a"), attempt("b"))

    results = asyncio.run(run())
    # No lock + a real yield mid-critical-section → both read stale totals and
    # both are admitted. This is exactly the race the real lock prevents.
    assert results == ["ok", "ok"]


# --- per-provider kill-switch -----------------------------------------------


def test_kill_switch_blocks_one_provider_only():
    engine = _engine(default_cap_usd=10.0, disabled_providers=frozenset({"fal"}))

    async def run():
        with pytest.raises(ProviderDisabled):
            await _reserve(engine, "op-1", 0.05, provider="fal")
        denied = await engine.store.get("op-1")
        # A different provider is unaffected by fal's kill-switch.
        ok = await _reserve(engine, "op-2", 0.05, provider="replicate")
        return denied, ok

    denied, ok = asyncio.run(run())
    assert denied.status == STATUS_DENIED
    assert "kill-switch" in denied.reason
    assert ok.status == STATUS_RESERVED


# --- unknown-cost handling (never silent $0) --------------------------------


def test_unknown_cost_rejected_under_cap_by_default():
    engine = _engine(default_cap_usd=10.0)

    async def run():
        with pytest.raises(UnknownCostRejected):
            await _reserve(engine, "op-1", None)
        return await engine.store.get("op-1")

    denied = asyncio.run(run())
    assert denied.status == STATUS_DENIED
    # Recorded with NULL cost, never a fabricated $0.
    assert denied.estimated_cost_usd is None


def test_unknown_cost_allowed_records_null_not_zero():
    engine = _engine(default_cap_usd=10.0, allow_unknown_cost=True)

    async def run():
        rec = await _reserve(engine, "op-1", None)
        return rec

    rec = asyncio.run(run())
    assert rec.status == STATUS_RESERVED
    assert rec.estimated_cost_usd is None  # not 0.0


def test_unknown_cost_allowed_when_no_cap():
    engine = _engine()  # no cap configured

    async def run():
        return await _reserve(engine, "op-1", None)

    rec = asyncio.run(run())
    assert rec.status == STATUS_RESERVED


def test_reconcile_unknown_final_keeps_estimate():
    engine = _engine(default_cap_usd=10.0)

    async def run():
        await _reserve(engine, "op-1", 0.05)
        await engine.reconcile(operation_id="op-1", status="succeeded", final_cost_usd=None)
        rec = await engine.store.get("op-1")
        summary = await engine.spend(consumer="acme")
        return rec, summary

    rec, summary = asyncio.run(run())
    assert rec.status == STATUS_COMMITTED
    assert rec.final_cost_usd is None
    # Effective spend keeps the estimate — never silently $0.
    assert rec.effective_cost() == 0.05
    assert summary["committed_usd"] == 0.05


# --- release frees the reservation ------------------------------------------


def test_release_frees_budget():
    engine = _engine(default_cap_usd=0.10)

    async def run():
        await _reserve(engine, "op-1", 0.08)
        await engine.release("op-1")
        # Reservation freed → a second 0.08 now fits.
        second = await _reserve(engine, "op-2", 0.08)
        return await engine.store.get("op-1"), second

    released, second = asyncio.run(run())
    assert released.status == STATUS_RELEASED
    assert second.status == STATUS_RESERVED


def test_reconcile_failed_releases_not_commits():
    engine = _engine(default_cap_usd=10.0)

    async def run():
        await _reserve(engine, "op-1", 0.05)
        await engine.reconcile(operation_id="op-1", status="failed")
        rec = await engine.store.get("op-1")
        summary = await engine.spend(consumer="acme")
        return rec, summary

    rec, summary = asyncio.run(run())
    assert rec.status == STATUS_RELEASED
    assert summary["committed_usd"] == 0.0


# --- scoped reads: no cross-consumer leakage --------------------------------


def test_scoped_read_isolates_consumers():
    engine = _engine(default_cap_usd=10.0)

    async def run():
        await _reserve(engine, "a1", 0.05, consumer="alpha")
        await _reserve(engine, "b1", 0.07, consumer="beta")
        alpha = await engine.spend(consumer="alpha")
        beta = await engine.spend(consumer="beta")
        return alpha, beta

    alpha, beta = asyncio.run(run())
    assert {r["consumer"] for r in alpha["records"]} == {"alpha"}
    assert {r["consumer"] for r in beta["records"]} == {"beta"}
    assert len(alpha["records"]) == 1


def test_spend_all_projects_reports_no_single_cap():
    # A consumer cap counts all of its projects; a project sub-cap is optional.
    # An all-projects aggregate read must NOT report a single cap as the remaining budget.
    engine = _engine(default_cap_usd=10.0)

    async def run():
        await _reserve(engine, "a", 0.05, consumer="acme", project="p1")
        await _reserve(engine, "b", 0.07, consumer="acme", project="p2")
        aggregate = await engine.spend(consumer="acme")  # project omitted
        scoped = await engine.spend(consumer="acme", project="p1")
        return aggregate, scoped

    aggregate, scoped = asyncio.run(run())
    assert aggregate["cap_usd"] is None
    assert aggregate["remaining_usd"] is None
    assert round(aggregate["reserved_usd"], 6) == 0.12  # both projects summed
    # The default cap is consumer-wide, so a concrete project reports it against
    # every project's spend, the same total reserve() enforces.
    assert scoped["cap_usd"] == 10.0
    assert scoped["cap_scope"] == "consumer"
    assert round(scoped["remaining_usd"], 6) == 9.88


def test_public_record_carries_no_secret_fields():
    engine = _engine(default_cap_usd=10.0)

    async def run():
        await _reserve(engine, "op-1", 0.05)
        return await engine.spend(consumer="acme")

    summary = asyncio.run(run())
    record = summary["records"][0]
    blob = str(record).lower()
    assert "api_key" not in blob and "fal_key" not in blob and "secret" not in blob


# --- immutability of attribution + retention -------------------------------


def test_reconcile_does_not_mutate_attribution():
    engine = _engine(default_cap_usd=10.0)

    async def run():
        await _reserve(engine, "op-1", 0.05, consumer="acme", project="p1")
        before = await engine.store.get("op-1")
        await engine.reconcile(operation_id="op-1", status="succeeded", final_cost_usd=0.05)
        after = await engine.store.get("op-1")
        return before, after

    before, after = asyncio.run(run())
    assert after.consumer == before.consumer
    assert after.project == before.project
    assert after.estimated_cost_usd == before.estimated_cost_usd
    assert after.pricing_source_ts == before.pricing_source_ts
    assert after.created_at == before.created_at


def test_concurrent_opposite_reconciliations_preserve_first_winner():
    engine = _suspending_engine()

    async def run():
        await _reserve(engine, "op-race", 0.05)
        winners = await asyncio.gather(
            engine.reconcile(
                operation_id="op-race", status="succeeded", final_cost_usd=0.04
            ),
            engine.reconcile(operation_id="op-race", status="failed"),
        )
        persisted = await engine.store.get("op-race")
        return winners, persisted

    winners, persisted = asyncio.run(run())
    assert persisted.status in {"committed", "released"}
    assert {winner.status for winner in winners} == {persisted.status}


def test_retention_prune_drops_old_rows():
    engine = _engine(default_cap_usd=10.0, retention_days=7)

    async def run():
        await _reserve(engine, "fresh", 0.01)
        # Backdate one record beyond the retention window.
        old = await engine.store.get("fresh")
        from dataclasses import replace

        await engine.store.update(
            replace(
                old,
                operation_id="stale",
                status=STATUS_RELEASED,
                created_at=_utcnow() - timedelta(days=30),
                updated_at=_utcnow() - timedelta(days=30),
            )
        )
        pruned = await engine.prune_expired()
        remaining = await engine.spend(consumer="acme")
        return pruned, remaining

    pruned, remaining = asyncio.run(run())
    assert pruned == 1
    assert {r["operation_id"] for r in remaining["records"]} == {"fresh"}


def test_retention_prune_preserves_unresolved_ambiguous_recovery_row():
    engine = _engine(default_cap_usd=10.0, retention_days=7)

    async def run():
        record = await engine.record_ambiguous(
            operation_id="ambiguous-old",
            consumer="acme",
            project="default",
            provider="fal",
            model="fal-ai/flux/dev",
            modality="image",
            estimated_cost_usd=None,
            pricing_source_ts=None,
            model_version=None,
        )
        from dataclasses import replace

        await engine.store.update(
            replace(record, created_at=_utcnow() - timedelta(days=30))
        )
        pruned = await engine.prune_expired()
        return pruned, await engine.store.get("ambiguous-old")

    pruned, retained = asyncio.run(run())
    assert pruned == 0
    assert retained is not None


def test_ambiguous_recovery_rejects_existing_operation_identity_collision():
    engine = _engine(default_cap_usd=10.0)

    async def run():
        await _reserve(engine, "provider-op", 0.05, consumer="tenant-a")
        with pytest.raises(LedgerOperationCollisionError):
            await engine.record_ambiguous(
                operation_id="provider-op",
                consumer="tenant-b",
                project="default",
                provider="fal",
                model="fal-ai/trellis",
                modality="image_to_3d",
                estimated_cost_usd=0.05,
                pricing_source_ts=_utcnow(),
                model_version=None,
            )

    asyncio.run(run())


def test_concurrent_ambiguous_append_cannot_overwrite_identity():
    engine = _suspending_engine()

    async def write(consumer):
        return await engine.record_ambiguous(
            operation_id="duplicate-provider-id",
            consumer=consumer,
            project="default",
            provider="fal",
            model="fal-ai/trellis",
            modality="image_to_3d",
            estimated_cost_usd=0.05,
            pricing_source_ts=_utcnow(),
            model_version=None,
        )

    async def run():
        results = await asyncio.gather(
            write("tenant-a"), write("tenant-b"), return_exceptions=True
        )
        return results, await engine.store.get("duplicate-provider-id")

    results, persisted = asyncio.run(run())
    assert sum(isinstance(item, LedgerOperationCollisionError) for item in results) == 1
    assert persisted.consumer in {"tenant-a", "tenant-b"}


def test_retention_prune_preserves_protected_attach_reservation():
    engine = _engine(default_cap_usd=10.0, retention_days=1)

    async def run():
        await _reserve(engine, "attach-pending", 0.05)
        await engine.protect_recovery_ids(("attach-pending",))
        record = await engine.store.get("attach-pending")
        old = _utcnow() - timedelta(days=2)
        await engine.store.update(replace(record, created_at=old, updated_at=old))
        return await engine.prune_expired(), await engine.store.get("attach-pending")

    pruned, retained = asyncio.run(run())
    assert pruned == 0
    assert retained is not None


def test_retention_prune_reclaims_explicitly_abandoned_legacy_reservation():
    engine = _engine(default_cap_usd=10.0, retention_days=1)

    async def run():
        await _reserve(engine, "legacy-reservation", 0.05)
        record = await engine.store.get("legacy-reservation")
        old = _utcnow() - timedelta(days=2)
        await engine.store.update(
            replace(record, reason=None, created_at=old, updated_at=old)
        )
        # Age alone is not abandonment. The owner explicitly confirms there
        # is no provider obligation, and persists that disposition first.
        assert await engine.prune_expired() == 0
        released = await engine.reconcile(
            operation_id="legacy-reservation", status="cancelled",
            reason="owner confirmed abandoned legacy reservation", force=True,
        )
        assert released.status == STATUS_RELEASED
        assert released.reason == "owner confirmed abandoned legacy reservation"
        await engine.store.update(replace(released, updated_at=old))
        return await engine.prune_expired(), await engine.store.get(
            "legacy-reservation"
        )

    pruned, retained = asyncio.run(run())
    assert pruned == 1
    assert retained is None


def test_a_free_request_is_admitted_after_spend_passes_the_cap():
    """Committed spend can exceed the cap (an operator settles an unknown-cost
    job, or lowers the cap); a $0 ComfyUI render still spends nothing
    (2026-10-08 run, cycle 78)."""
    engine = _engine(default_cap_usd=1.0)
    seen_caps = []

    async def run():
        await _reserve(engine, "resv-1", 0.9)
        await engine.attach_operation("resv-1", "prov-1")
        await engine.reconcile(operation_id="prov-1", status="succeeded", final_cost_usd=1.5)
        await _reserve(engine, "free-1", 0.0, provider="comfyui", model="sdxl", modality="text_to_image")
        with pytest.raises(BudgetExceeded):
            await _reserve(engine, "paid-1", 0.01)

        async def store_reserve(record, caps):
            seen_caps.append(caps)
            return True

        engine.store.reserve_within_cap = store_reserve
        await _reserve(engine, "free-2", 0.0, provider="comfyui", model="sdxl", modality="text_to_image")

    asyncio.run(run())
    # A free request is checked against no cap at all.
    assert seen_caps == [[]]


_MEDIA_LEDGER_SQL = (
    Path(__file__).resolve().parents[4] / "supabase/db/scripts/17-backend-media-ledger.sql"
)


async def _provision_media_ledger_schema(conn) -> None:
    """Apply the idempotent ledger script. Its RLS policy needs auth.role(),
    which a plain PostgreSQL lacks; an existing one (Supabase) is kept."""
    await conn.execute(
        "CREATE SCHEMA IF NOT EXISTS auth; "
        "DO $$ BEGIN IF to_regprocedure('auth.role()') IS NULL THEN "
        "CREATE FUNCTION auth.role() RETURNS text LANGUAGE sql AS "
        "'SELECT ''service_role''::text'; END IF; END $$;"
    )
    await conn.execute(_MEDIA_LEDGER_SQL.read_text(encoding="utf-8"))


# Both implementations execute the same behavioral retention contract. The
# PostgreSQL case is opt-in to a disposable database and provisions its own
# schema from the seed script.
@pytest.fixture(params=["memory", "postgres"])
def retention_engine(request, monkeypatch):
    import os
    from contextlib import asynccontextmanager
    from uuid import uuid4

    @asynccontextmanager
    async def opened():
        consumer = f"retention-{uuid4()}"
        conn = None
        if request.param == "postgres":
            url = os.getenv("ATLAS_TEST_MEDIA_LEDGER_POSTGRES_URL")
            if not url:
                pytest.skip("requires owned ATLAS_TEST_MEDIA_LEDGER_POSTGRES_URL")
            import asyncpg
            from media_ledger_postgres import PostgresLedgerStore

            conn = await asyncpg.connect(url)
            await _provision_media_ledger_schema(conn)
            store = PostgresLedgerStore(url)

            @asynccontextmanager
            async def acquire():
                yield conn

            monkeypatch.setattr(store, "_acquire", acquire)
        else:
            store = InMemoryLedgerStore()
        engine = BudgetEngine(
            MediaBudgetConfig(enabled=True, default_cap_usd=1, retention_days=30),
            store,
        )
        try:
            yield engine, consumer
        finally:
            if conn is not None:
                await conn.execute(
                    "DELETE FROM public.media_spend_ledger WHERE consumer=$1", consumer
                )
                await conn.close()

    return opened


async def _age_submitted_retention_record(store, operation_id, now):
    old = now - timedelta(days=31)
    if isinstance(store, InMemoryLedgerStore):
        record = await store.get(operation_id)
        await store.update(replace(record, updated_at=old))
    else:
        # Attach/clear use database now(), independently of the Python clock.
        # Age only this test-owned row's mutable timestamp, then fetch it back.
        async with store._acquire() as conn:
            await conn.execute(
                "UPDATE public.media_spend_ledger SET updated_at=$2 "
                "WHERE operation_id=$1", operation_id, old,
            )
    persisted = await store.get(operation_id)
    assert persisted.updated_at == old
    assert persisted.updated_at < now - timedelta(days=30)


@pytest.mark.parametrize("attach_mode", ["normal", "recovered", "ambiguous"])
def test_unsettled_retention_holds_cap_and_settles_once(
    retention_engine, monkeypatch, attach_mode
):
    import media_ledger

    now = _utcnow()
    clock = [now - timedelta(days=31)]
    monkeypatch.setattr(media_ledger, "_utcnow", lambda: clock[0])

    async def run():
        async with retention_engine() as (engine, consumer):
            reservation_id, operation_id = f"{consumer}-resv", f"{consumer}-op"
            original = await _reserve(engine, reservation_id, 1, consumer=consumer)
            if attach_mode == "ambiguous":
                await engine.protect_recovery_ids((reservation_id,))
            if attach_mode == "recovered":
                # Protection is advisory; its absence/failure cannot erase debt.
                await engine.protect_attach_ids((reservation_id,))
                await engine.clear_attach_protection(reservation_id)
            clock[0] = now
            assert await engine.prune_expired() == 0
            await engine.attach_operation(reservation_id, operation_id)
            await engine.clear_attach_protection(operation_id)
            attached = await engine.store.get(operation_id)
            assert attached.status == STATUS_SUBMITTED
            if attach_mode != "ambiguous":
                assert attached.reason is None
            assert attached.created_at == original.created_at
            assert attached.estimated_cost_usd == original.estimated_cost_usd
            await _age_submitted_retention_record(engine.store, operation_id, now)
            assert await engine.prune_expired() == 0
            assert await engine.store.totals(consumer, "default") == (1, 0)
            with pytest.raises(BudgetExceeded):
                await _reserve(engine, f"{consumer}-second", 1, consumer=consumer)
            settled = await engine.reconcile(
                operation_id=operation_id, status="succeeded", final_cost_usd=1
            )
            # A settlement of an old reservation must survive until the next
            # retry can observe its winner, even if its acknowledgement is lost.
            assert await engine.prune_expired() == 0
            for _ in range(2):
                assert await engine.reconcile(
                    operation_id=operation_id, status="succeeded", final_cost_usd=1
                ) == settled
            assert await engine.store.totals(consumer, "default") == (0, 1)
            clock[0] = now + timedelta(days=31)
            await engine.prune_expired()
            assert await engine.store.get(operation_id) is None

    asyncio.run(run())


@pytest.mark.parametrize("outcome", ["abandoned", "failed", "cancelled", "denied"])
def test_terminal_retention_and_explicit_legacy_disposition(
    retention_engine, monkeypatch, outcome
):
    import media_ledger

    now = _utcnow()
    clock = [now - timedelta(days=31)]
    monkeypatch.setattr(media_ledger, "_utcnow", lambda: clock[0])

    async def run():
        async with retention_engine() as (engine, consumer):
            operation_id = f"{consumer}-legacy"
            if outcome == "denied":
                with pytest.raises(BudgetExceeded):
                    await _reserve(engine, operation_id, 2, consumer=consumer)
            else:
                await _reserve(engine, operation_id, 1, consumer=consumer)
                clock[0] = now
                assert await engine.prune_expired() == 0
                reason = "owner confirmed abandoned legacy reservation"
                settled = await engine.reconcile(
                    operation_id=operation_id,
                    status="cancelled" if outcome == "abandoned" else outcome,
                    reason=reason if outcome == "abandoned" else None, force=True,
                )
                assert settled.status == STATUS_RELEASED
                if outcome == "abandoned":
                    assert settled.reason == reason
                assert await engine.prune_expired() == 0
            clock[0] = now + timedelta(days=31)
            assert await engine.prune_expired() == 1
            assert await engine.store.get(operation_id) is None

    asyncio.run(run())
