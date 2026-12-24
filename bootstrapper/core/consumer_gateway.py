"""``gateway_routes:`` in a consumer manifest: Kong routes to consumer upstreams (#2164).

Each entry makes Kong serve ``<name>.localhost`` from an upstream the consumer
declares. The route always sits behind the dashboard basic-auth gate: the
manifest has no field that could remove it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import re
from typing import Any

from core.consumer_schema import ConsumerManifestError, _host_mapping

_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
_UPSTREAM_HOST_RE = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?")
_ALLOWED_KEYS = frozenset({"name", "upstream_host", "upstream_port"})


@dataclass(frozen=True)
class GatewayRoute:
    """Kong serves ``host`` from ``http://upstream_host:upstream_port/``."""

    name: str
    upstream_host: str
    upstream_port: int

    @property
    def host(self) -> str:
        return f"{self.name}.localhost"


def _route_name(raw: Any, *, origin: str) -> str:
    from services.topology import get_topology  # noqa: PLC0415 - cycle

    name = str(raw or "")
    if not _NAME_RE.fullmatch(name):
        raise ConsumerManifestError(
            f"gateway_routes name {name!r} must be 1 to 41 lowercase letters, digits or "
            f"hyphens, and start with a letter or digit ({origin})"
        )
    if f"{name}.localhost" in get_topology().aliases:
        raise ConsumerManifestError(
            f"gateway_routes name {name!r} is taken: Atlas serves {name}.localhost ({origin})"
        )
    return name


def _upstream(raw: Mapping[str, Any], *, name: str, origin: str) -> tuple[str, int]:
    host, port = raw.get("upstream_host"), raw.get("upstream_port")
    if not isinstance(host, str) or not _UPSTREAM_HOST_RE.fullmatch(host):
        raise ConsumerManifestError(
            f"gateway_routes[{name!r}].upstream_host must be a lowercase host name without "
            f"a scheme, port or path ({origin})"
        )
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ConsumerManifestError(
            f"gateway_routes[{name!r}].upstream_port must be an integer from 1 to 65535 ({origin})"
        )
    return host, port


def parse_gateway_routes(
    data: Mapping[str, Any], origin: str, taken: Iterable[GatewayRoute] = ()
) -> list[GatewayRoute]:
    """The block's routes. ``taken`` holds the routes of earlier manifests."""
    block = data.get("gateway_routes")
    if not block:
        return []
    if not isinstance(block, list):
        raise ConsumerManifestError(f"gateway_routes must be a list ({origin})")
    names = {route.name for route in taken}
    routes = []
    for entry in block:
        raw = _host_mapping(entry, _ALLOWED_KEYS, label="gateway_routes entry", origin=origin)
        name = _route_name(raw.get("name"), origin=origin)
        if name in names:
            raise ConsumerManifestError(f"duplicate gateway_routes name {name!r} ({origin})")
        names.add(name)
        routes.append(GatewayRoute(name, *_upstream(raw, name=name, origin=origin)))
    return routes
