"""FastAPI app construction for the Backend (#1045 PR 1, #2292).

``main.py`` keeps the routes and registers its startup and shutdown work on a
``LifespanHooks`` registry. This module owns the app object, the exception
handlers, the Prometheus and OpenTelemetry wiring, and the lifespan driver.

It must not import ``main``. The hooks that read ``main``'s globals are
registered there, so this module never needs to see them.
"""

from __future__ import annotations

import logging
import math
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import AsyncIterator, Awaitable, Callable

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from prometheus_fastapi_instrumentator import Instrumentator
from redis.exceptions import RedisError

from db_connection import PoolSaturatedError
from observability import configure_otel
from shared_state import StateStoreUnavailable, state_store_detail

Hook = Callable[[], Awaitable[None]]


class LifespanHooks:
    """Ordered Backend startup and shutdown work, registered by ``main.py``.

    Startup hooks run in registration order before the app serves traffic. A
    startup failure raises before the ``try`` in ``lifespan``, so no shutdown
    work runs for a partly started app.

    Shutdown runs every ``before_close`` hook, then every closer. A closer that
    raises is logged and the remaining closers still run. The first failure is
    re-raised once all of them have run.
    """

    def __init__(self, logger: logging.Logger) -> None:
        self.logger = logger
        self.startup: list[Hook] = []
        self.before_close: list[Hook] = []
        self.closers: list[tuple[str, Hook]] = []

    @asynccontextmanager
    async def lifespan(self, app: FastAPI) -> AsyncIterator[None]:
        for hook in self.startup:
            await hook()
        try:
            yield
        finally:
            for hook in self.before_close:
                await hook()
            shutdown_error: Exception | None = None
            for component, closer in self.closers:
                try:
                    await closer()
                except Exception as exc:
                    self.logger.error("Failed to close %s: %s", component, exc)
                    if shutdown_error is None:
                        shutdown_error = exc
            if shutdown_error is not None:
                raise shutdown_error


async def invalid_request_handler(_request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": jsonable_encoder(
            exc.errors(),
            custom_encoder={float: lambda value: value if math.isfinite(value) else str(value)},
        )},
    )


async def redis_state_unavailable_handler(_request: Request, _exc: RedisError):
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": state_store_detail()},
    )


async def configured_state_unavailable_handler(
    _request: Request, _exc: StateStoreUnavailable
):
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": state_store_detail()},
    )


async def pg_pool_saturated_handler(_request: Request, exc: PoolSaturatedError):
    """Temporary overload (#1171): every pool slot stayed busy past the
    acquisition deadline. Distinct from a connectivity failure — readiness
    stays green — so clients get a stable 503 + Retry-After instead of an
    open-ended queue. The message carries occupancy only, never the DSN."""
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": str(exc)},
        headers={"Retry-After": "1"},
    )


def create_app(
    *,
    project_name: str,
    lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]],
) -> FastAPI:
    """Build the Backend app: metadata, lifespan, exception handlers, tracing and metrics.

    Tracing is configured before metrics, and both before ``main.py`` adds its
    routes, so the ``/metrics`` route and middleware order match earlier releases.
    """
    app = FastAPI(
        title=f"{project_name} Backend",
        description=f"Backend API for {project_name}",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_exception_handler(RequestValidationError, invalid_request_handler)
    app.add_exception_handler(RedisError, redis_state_unavailable_handler)
    app.add_exception_handler(StateStoreUnavailable, configured_state_unavailable_handler)
    app.add_exception_handler(PoolSaturatedError, pg_pool_saturated_handler)

    configure_otel(app)

    # Prometheus metrics — emits standard HTTP server metrics
    # (http_request_duration_seconds, http_requests_total by route/method/status).
    # Scraped by the observability bundle's Prometheus at backend:8000/metrics.
    # Always on; the endpoint sits unscraped when PROMETHEUS_SOURCE=disabled.
    # excluded_handlers keeps diagnostics out of the request
    # histogram (self-referential series + healthcheck noise pollute
    # rate() queries). should_group_status_codes folds 2xx/3xx/4xx/5xx
    # into class buckets, bounding the status_code label cardinality.
    Instrumentator(
        excluded_handlers=["/metrics", "/health", "/ready"],
        should_group_status_codes=True,
    ).instrument(app).expose(app, endpoint="/metrics")
    return app
