"""Lifespan ordering and shutdown error aggregation in app_factory (#2292).

These tests import ``app_factory`` only. They must not import ``main``: the
point of ``LifespanHooks`` is that the lifecycle runs without the Backend's
module globals, so a regression that reintroduces the import shows up here.
"""

from __future__ import annotations

import asyncio
import logging

import pytest
from fastapi import FastAPI

import app_factory
from app_factory import LifespanHooks

LOGGER = logging.getLogger("test_app_factory")


def _recorder(events: list[str], name: str):
    async def hook() -> None:
        events.append(name)

    return hook


def _failing(events: list[str], name: str, error: Exception):
    async def hook() -> None:
        events.append(name)
        raise error

    return hook


def test_startup_hooks_run_in_order_before_the_app_serves():
    events: list[str] = []
    hooks = LifespanHooks(LOGGER)
    hooks.startup.extend([_recorder(events, "startup-1"), _recorder(events, "startup-2")])

    async def run() -> None:
        async with hooks.lifespan(FastAPI()):
            events.append("serving")

    asyncio.run(run())
    assert events == ["startup-1", "startup-2", "serving"]


def test_before_close_hooks_run_before_every_closer():
    events: list[str] = []
    hooks = LifespanHooks(LOGGER)
    hooks.before_close.append(_recorder(events, "before-close"))
    hooks.closers.extend(
        [("first", _recorder(events, "closer-1")), ("second", _recorder(events, "closer-2"))]
    )

    async def run() -> None:
        async with hooks.lifespan(FastAPI()):
            events.append("serving")

    asyncio.run(run())
    assert events == ["serving", "before-close", "closer-1", "closer-2"]


def test_startup_failure_runs_no_closer_and_no_before_close():
    events: list[str] = []
    hooks = LifespanHooks(LOGGER)
    hooks.startup.extend(
        [_recorder(events, "startup-1"), _failing(events, "startup-2", RuntimeError("boot"))]
    )
    hooks.startup.append(_recorder(events, "startup-3-never-runs"))
    hooks.before_close.append(_recorder(events, "before-close"))
    hooks.closers.append(("research service", _recorder(events, "closer")))

    async def run() -> None:
        async with hooks.lifespan(FastAPI()):
            events.append("serving")  # pragma: no cover - startup must fail first

    with pytest.raises(RuntimeError, match="boot"):
        asyncio.run(run())
    assert events == ["startup-1", "startup-2"]


def test_all_closers_run_after_one_fails_and_the_first_error_is_raised(caplog):
    events: list[str] = []
    hooks = LifespanHooks(logging.getLogger("test_app_factory.shutdown"))
    hooks.closers.extend(
        [
            ("research service", _failing(events, "research", ValueError("research"))),
            ("Postgres pools", _recorder(events, "postgres")),
            ("n8n client", _failing(events, "n8n", RuntimeError("n8n"))),
            ("media operation store", _recorder(events, "operations")),
        ]
    )

    async def run() -> None:
        async with hooks.lifespan(FastAPI()):
            events.append("serving")

    with caplog.at_level(logging.ERROR, logger="test_app_factory.shutdown"):
        with pytest.raises(ValueError, match="research"):
            asyncio.run(run())

    assert events == ["serving", "research", "postgres", "n8n", "operations"]
    messages = [record.getMessage() for record in caplog.records]
    assert messages == [
        "Failed to close research service: research",
        "Failed to close n8n client: n8n",
    ]


def test_create_app_sets_metadata_handlers_and_observability_in_order(monkeypatch):
    from db_connection import PoolSaturatedError
    from fastapi.exceptions import RequestValidationError
    from redis.exceptions import RedisError
    from shared_state import StateStoreUnavailable

    calls: list[tuple] = []

    class FakeInstrumentator:
        def __init__(self, **kwargs):
            calls.append(("init", kwargs))

        def instrument(self, app):
            calls.append(("instrument", app))
            return self

        def expose(self, app, endpoint):
            calls.append(("expose", endpoint))
            return self

    def fake_configure_otel(app):
        calls.append(("otel", app))
        return False

    monkeypatch.setattr(app_factory, "Instrumentator", FakeInstrumentator)
    monkeypatch.setattr(app_factory, "configure_otel", fake_configure_otel)

    async def lifespan(_app):
        yield

    app = app_factory.create_app(project_name="demo", lifespan=lifespan)

    assert app.title == "demo Backend"
    assert app.description == "Backend API for demo"
    assert app.version == "0.1.0"
    assert {RequestValidationError, RedisError, StateStoreUnavailable, PoolSaturatedError} <= set(
        app.exception_handlers
    )
    assert calls == [
        ("otel", app),
        (
            "init",
            {"excluded_handlers": ["/metrics", "/health", "/ready"], "should_group_status_codes": True},
        ),
        ("instrument", app),
        ("expose", "/metrics"),
    ]
