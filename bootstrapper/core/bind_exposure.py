"""Which interfaces the published ports bind to, and who accepted it (#1035).

``INGRESS_BIND_IP`` covers Kong and Open WebUI. ``HOST_BIND_IP`` covers every
other published port, and some of those services have no login. This module
imports no view code: the launch plan and ``doctor`` both use it.
"""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Mapping
from typing import Any

ACK_VALUE = "admin-ports-exposed"
DEFAULT_BIND = "127.0.0.1:"
_KEYS = ("HOST_BIND_IP", "INGRESS_BIND_IP", "ADMIN_BIND_ACK")


def is_loopback_prefix(prefix: str) -> bool:
    """True for ``127.0.0.1:``, ``localhost:`` and ``[::1]:``. Empty binds every
    interface."""
    host = prefix.strip().rstrip(":").strip("[]")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def merged_env(file_env: Mapping[str, str]) -> dict[str, str]:
    """``file_env`` with exported bind variables on top, as Compose reads them."""
    return {**file_env, **{key: os.environ[key] for key in _KEYS if key in os.environ}}


def effective_binds(env: Mapping[str, str]) -> tuple[str, str]:
    """``(ingress, admin)`` prefixes, resolved as the compose fragments do."""
    admin = env.get("HOST_BIND_IP", DEFAULT_BIND)
    return env.get("INGRESS_BIND_IP") or admin, admin


def admin_bind_findings(env: Mapping[str, str]) -> list[str]:
    """Why the launch must stop, or nothing when the administrative bind is safe
    or accepted."""
    _ingress, admin = effective_binds(env)
    if is_loopback_prefix(admin) or env.get("ADMIN_BIND_ACK", "").strip() == ACK_VALUE:
        return []
    return [
        f"HOST_BIND_IP={admin or '(empty: every interface)'} publishes every administrative port "
        "to the network, and some of those services have no login. To share only Kong and Open "
        f"WebUI, set HOST_BIND_IP={DEFAULT_BIND} and INGRESS_BIND_IP. To accept the exposure, "
        f"set ADMIN_BIND_ACK={ACK_VALUE} in .env."
    ]


def doctor_check_bind_exposure(starter: Any) -> dict:
    """``doctor`` row: ``fail`` when the launch would stop, ``warn`` when accepted."""
    env = merged_env(starter.config_parser.parse_env_file())
    ingress, admin = effective_binds(env)
    findings = admin_bind_findings(env)
    if findings:
        status, message = "fail", findings[0]
    elif not is_loopback_prefix(admin):
        status = "warn"
        message = f"Administrative ports bind to {admin or 'every interface'}, accepted by ADMIN_BIND_ACK."
    elif not is_loopback_prefix(ingress):
        status = "pass"
        message = f"Only Kong and Open WebUI bind to {ingress}; administrative ports stay on loopback."
    else:
        status, message = "pass", "Every published port stays on loopback."
    return {"id": "bind-exposure", "status": status, "message": message, "details": {}}


doctor_check_bind_exposure.doctor_id = "bind-exposure"  # type: ignore[attr-defined]
