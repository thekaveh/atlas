"""TTL-free coordination leases (#1040).

A lease is stored as ``<body>@<expires_ms>``. The Lua prelude treats an expired
value as absent, so the key carries no Redis TTL and ``volatile-lru`` cannot
evict a live lease. A bounded reaper deletes expired keys. A value written
without the suffix (by code from before this change) keeps its Redis TTL and
still blocks a second owner until that TTL expires.

``maybe_reap`` also paces the reaper for RAG job records (#2287).
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable

LEASE_LUA = """
local function now_ms() local t = redis.call('TIME'); return t[1] * 1000 + math.floor(t[2] / 1000) end
local function lease_live(raw)
    if not raw then return nil end
    local body, exp = string.match(raw, '^(.*)@(%d+)$')
    if not body then return raw end
    if tonumber(exp) <= now_ms() then return nil end
    return body
end
local function lease_get(key) return lease_live(redis.call('GET', key)) end
local function lease_put(key, body, seconds)
    redis.call('SET', key, body .. '@' .. string.format('%.0f', now_ms() + seconds * 1000))
end
"""

_REAP_LUA = LEASE_LUA + """
local deleted = 0
for _, key in ipairs(KEYS) do
    if lease_live(redis.call('GET', key)) == nil then
        redis.call('DEL', key)
        deleted = deleted + 1
    end
end
return deleted
"""

_SUFFIX = re.compile(r"^(?P<body>.*)@(?P<exp>\d+)$", re.DOTALL)
_REAP_INTERVAL_SECONDS = 60
_reap_state: dict[str, dict[str, Any]] = {}


def _now_ms() -> int:
    return int(time.time() * 1000)


def _lease_body(raw: str | None) -> str | None:
    """Python twin of ``lease_live``: the body, or None when absent or expired."""
    if raw is None:
        return None
    match = _SUFFIX.match(raw)
    if match is None:
        return raw
    if int(match.group("exp")) <= _now_ms():
        return None
    return match.group("body")


def reap_expired_leases(client: Any, prefix: str, count: int = 200) -> int:
    """Delete expired leases in one ``SCAN`` page under ``prefix``."""
    state = _reap_state.setdefault(prefix, {"cursor": 0, "next_at": 0.0})
    cursor, keys = client.scan(cursor=state["cursor"], match=f"{prefix}*", count=count)
    state["cursor"] = cursor
    if not keys:
        return 0
    return int(client.eval(_REAP_LUA, len(keys), *keys))


def maybe_reap(
    client: Any, prefix: str, reap: Callable[[Any, str], int] = reap_expired_leases
) -> None:
    """Run one reaper page at most once per interval per process. Best effort."""
    try:
        state = _reap_state.setdefault(prefix, {"cursor": 0, "next_at": 0.0})
        now = time.monotonic()
        if now < state["next_at"]:
            return
        state["next_at"] = now + _REAP_INTERVAL_SECONDS
        reap(client, prefix)
    except Exception:  # noqa: BLE001 - a failed reap must never fail a claim
        return
