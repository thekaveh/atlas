"""Consumer-wide and project-scoped media spend caps (#1383).

A cap on a consumer counts that consumer's spend across all of its projects, so
a user cannot reset it by naming a new project. A "consumer:project" key is a
sub-cap nested inside that total. Each contract runs on the in-memory store and,
when ATLAS_TEST_MEDIA_LEDGER_POSTGRES_URL is set, on the PostgreSQL store.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from media_ledger import (
    STATUS_DENIED,
    STATUS_RESERVED,
    BudgetEngine,
    BudgetExceeded,
    InMemoryLedgerStore,
    MediaBudgetConfig,
    _utcnow,
)


def _engine(**overrides) -> BudgetEngine:
    cfg = MediaBudgetConfig(enabled=True, store="memory", **overrides)
    return BudgetEngine(cfg, InMemoryLedgerStore())


_ATTRIBUTION = {
    "consumer": "acme",
    "project": "default",
    "provider": "fal",
    "model": "fal-ai/trellis",
    "modality": "image_to_3d",
}


async def _reserve(engine, op_id, cost, **attribution):
    return await engine.reserve(
        operation_id=op_id,
        estimated_cost_usd=cost,
        pricing_source_ts=_utcnow(),
        **(_ATTRIBUTION | attribution),
    )


class _YieldingStore(InMemoryLedgerStore):
    """Yields between the admission check and the append, so gathered reservations interleave."""

    async def append(self, record):
        await asyncio.sleep(0)  # yield in the check→append gap
        await super().append(record)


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


# --- consumer-wide caps count every project of the consumer -----------------

_SCOPE_CONSUMERS = ("acme", "beta")


@pytest.fixture(params=["memory", "postgres"])
def scoped_engine(request, monkeypatch):
    """Opens a BudgetEngine on each store, so the cap-scope contract runs on both.

    The PostgreSQL case needs the owned ATLAS_TEST_MEDIA_LEDGER_POSTGRES_URL, as
    the retention tests do, and clears the consumers it uses before and after.
    """
    import os
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def opened(**config):
        conn = None
        if request.param == "postgres":
            url = os.getenv("ATLAS_TEST_MEDIA_LEDGER_POSTGRES_URL")
            if not url:
                pytest.skip("requires owned ATLAS_TEST_MEDIA_LEDGER_POSTGRES_URL")
            import asyncpg
            from media_ledger_postgres import PostgresLedgerStore

            conn = await asyncpg.connect(url)
            await _provision_media_ledger_schema(conn)
            clear = "DELETE FROM public.media_spend_ledger WHERE consumer = ANY($1::text[])"
            await conn.execute(clear, list(_SCOPE_CONSUMERS))
            store = PostgresLedgerStore(url)

            @asynccontextmanager
            async def acquire():
                yield conn

            monkeypatch.setattr(store, "_acquire", acquire)
        else:
            store = InMemoryLedgerStore()
        try:
            cfg = MediaBudgetConfig(enabled=True, store=request.param, **config)
            yield BudgetEngine(cfg, store)
        finally:
            if conn is not None:
                await conn.execute(clear, list(_SCOPE_CONSUMERS))
                await conn.close()

    return opened


def test_consumer_cap_is_not_bypassed_by_switching_projects(scoped_engine):
    # A user at the consumer cap who sends a new project name stays denied.
    async def run():
        async with scoped_engine(consumer_caps={"acme": 0.10}) as engine:
            await _reserve(engine, "op-1", 0.06, project="p1")
            with pytest.raises(BudgetExceeded):
                await _reserve(engine, "op-2", 0.06, project="p2")
            return await engine.store.get("op-2")

    denied = asyncio.run(run())
    assert denied.status == STATUS_DENIED
    assert "acme" in denied.reason


def test_default_cap_is_not_bypassed_by_switching_projects(scoped_engine):
    # MEDIA_BUDGET_DEFAULT_USD with no consumer key is also consumer-wide.
    async def run():
        async with scoped_engine(default_cap_usd=0.10) as engine:
            await _reserve(engine, "op-1", 0.06, project="p1")
            with pytest.raises(BudgetExceeded):
                await _reserve(engine, "op-2", 0.06, project="p2")
            # The default applies per consumer, so another consumer is unaffected.
            return await _reserve(engine, "op-3", 0.06, consumer="beta", project="p2")

    admitted = asyncio.run(run())
    assert admitted.status == STATUS_RESERVED


def test_project_sub_cap_still_limits_its_own_project(scoped_engine):
    # With no consumer-wide cap, a "consumer:project" cap limits only that project.
    async def run():
        async with scoped_engine(consumer_caps={"acme:demo": 1.0}) as engine:
            await _reserve(engine, "demo-1", 0.9, project="demo")
            with pytest.raises(BudgetExceeded):
                await _reserve(engine, "demo-2", 0.2, project="demo")
            return await _reserve(engine, "other-1", 5.0, project="other")

    assert asyncio.run(run()).status == STATUS_RESERVED


def test_project_sub_cap_stays_nested_under_consumer_cap(scoped_engine):
    # A sub-cap above the consumer cap cannot lift the consumer past its total.
    async def run():
        async with scoped_engine(consumer_caps={"acme": 0.10, "acme:demo": 1.0}) as engine:
            await _reserve(engine, "other-1", 0.06, project="other")
            with pytest.raises(BudgetExceeded):
                await _reserve(engine, "demo-1", 0.06, project="demo")

    asyncio.run(run())


def test_consumer_cap_does_not_count_other_consumers(scoped_engine):
    async def run():
        async with scoped_engine(consumer_caps={"acme": 0.10}) as engine:
            await _reserve(engine, "a-1", 0.09, consumer="acme", project="p1")
            return await _reserve(engine, "b-1", 0.09, consumer="beta", project="p1")

    assert asyncio.run(run()).status == STATUS_RESERVED


def test_concurrent_reservations_across_projects_admit_exactly_one():
    # The consumer-wide total is shared by every project, so two projects
    # racing for the last budget must admit one reservation, not both.
    cfg = MediaBudgetConfig(enabled=True, store="memory", consumer_caps={"acme": 0.10})
    engine = BudgetEngine(cfg, _YieldingStore())

    async def run():
        async def attempt(op_id, project):
            try:
                await _reserve(engine, op_id, 0.06, project=project)
                return "ok"
            except BudgetExceeded:
                return "denied"

        results = await asyncio.gather(attempt("a", "p1"), attempt("b", "p2"))
        reserved, committed = await engine.store.totals("acme")
        return results, reserved

    results, reserved = asyncio.run(run())
    assert sorted(results) == ["denied", "ok"]
    assert round(reserved, 6) == 0.06


def test_spend_reports_a_project_sub_cap_against_its_own_spend():
    engine = _engine(consumer_caps={"acme:p1": 1.0})

    async def run():
        await _reserve(engine, "a", 0.05, consumer="acme", project="p1")
        await _reserve(engine, "b", 0.07, consumer="acme", project="p2")
        return await engine.spend(consumer="acme", project="p1")

    scoped = asyncio.run(run())
    assert scoped["cap_scope"] == "project"
    assert scoped["cap_usd"] == 1.0
    assert round(scoped["remaining_usd"], 6) == 0.95
