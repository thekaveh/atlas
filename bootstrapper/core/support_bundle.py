"""Redacted, versioned doctor support bundle (#1057).

``./start.sh doctor --bundle PATH`` and ``./start.sh --support-bundle PATH``
(on a failed start, in the Textual app and under ``--no-tui``) package the
doctor checks, the effective configuration with the file that set each key,
and a log excerpt into one local ``.tar.gz`` a user can attach to an issue.

What goes in is an allowlist (``ALLOWLIST`` below, documented in
docs/operations/index.md §4.1): check id/status/message, findings with their
corrective action, configuration keys matching ``CONFIG_KEY_PATTERNS`` and
the redacted log tails. Check ``details`` payloads and every other
configuration key are omitted, and counted, unless the caller opts in.

Redaction is best-effort, applied to every string before it is written:
known secret values from the environment, URL credentials, auth headers,
``KEY=value`` assignments whose key names a secret, PEM private keys and
common token shapes. Nothing is sent anywhere: collection blocks any socket
connection that would leave the machine, and the user sees a preview before
the file is written.
"""

from __future__ import annotations

import datetime
import errno
import gzip
import io
import ipaddress
import json
import os
import platform
import re
import socket
import tarfile
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator
from urllib.parse import quote

from utils.atomic_write import decode_env_assignment, env_lines
from .support_bundle_logs import ANSI as _ANSI, LogSnapshot, log_entry, replace_at_boundary, tail_text

SCHEMA_VERSION = "atlas-support-bundle/1"
REDACTED = "[REDACTED]"
ARCHIVE_ROOT = "atlas-support-bundle"

#: Configuration keys the default bundle includes. Everything else is omitted
#: (and counted) unless the caller opts in with ``include_unlisted``.
CONFIG_KEY_PATTERNS = (
    re.compile(r"^[A-Z0-9_]+_SOURCE$"),
    re.compile(r"^(?:BASE_PORT|[A-Z0-9_]+_PORT)$"),
    re.compile(r"^[A-Z0-9_]*MODELS?$"),
    re.compile(r"^(?:PROJECT_NAME|ATLAS_PROFILE_APPLIED|COMPOSE_PROFILES|HOST_BIND_IP)$"),
)
#: Fields of a check result the default bundle keeps; ``details`` is opt-in.
CHECK_FIELDS = ("id", "status", "message")
ALLOWLIST = {
    "checks": list(CHECK_FIELDS),
    "config": [pattern.pattern for pattern in CONFIG_KEY_PATTERNS],
    "logs": "redacted tail of each log source, capped per file",
}

_SECRET_NAME = re.compile(
    r"(PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|ACCESS_KEY|PRIVATE_KEY|"
    r"CREDENTIAL|SALT|JWT|COOKIE|_KEY$|^KEY$|_PASS$|_PWD$|"
    # user/password pairs; mode toggles such as BACKEND_KONG_AUTH stay visible.
    r"(?:NEO4J|GRAPH_DB|BASIC)_AUTH$)",
    re.IGNORECASE,
)
_MIN_SECRET_LEN = 6
#: A short value made only of these is an enum toggle (``disabled``), not a
#: secret worth matching by value; the patterns still catch it as
#: ``KEY=value``. Longer lowercase values (``correcthorsebattery``) are
#: passphrases and are scrubbed, which also scrubs public .env.example
#: placeholders such as ``atlas-db-password`` (harmless over-redaction).
_WORDLIKE = re.compile(r"^[a-z_-]{1,11}$")
# Every quantifier is bounded: an unbounded prefix class made one long log
# line quadratic (a 40k-character line took about a minute).
_W = r"[A-Za-z0-9_.-]{0,64}"
_SECRET_WORD = (
    rf"{_W}(?:password|passwd|secret|token(?![a-z])|api[_-]?key|access[_-]?key"
    rf"|private[_-]?key|[_-]key(?![a-z])|(?:neo4j|graph[_-]db|basic)[_-]auth(?![a-z])"
    rf"|credential|salt){_W}"
)
_KEY_WORD = re.compile(_SECRET_WORD, re.IGNORECASE)
_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # A key block, including one cut off at either end of a log window.
    (re.compile(
        r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----.*?"
        r"(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----|\Z)",
        re.DOTALL,
    ), REDACTED),
    (re.compile(r"\A(?:(?!-----BEGIN ).)*?-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----", re.DOTALL),
     REDACTED),
    # URL credentials: user:password (the password may contain '/' or '@',
    # so the match runs to the last '@' of the token) or a token.
    (re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.-]{0,31}://)[^/\s@:]{0,256}:\S{1,256}@"),
     rf"\1{REDACTED}@"),
    (re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.-]{0,31}://)[^/\s@:]{1,256}@"), rf"\1{REDACTED}@"),
    (re.compile(
        r"(?im)\b((?:proxy-)?(?:authorization|x-api-key|api-key|apikey|x-auth-token|"
        r"cookie|set-cookie)\s*:\s*)(?!\[REDACTED\]).+$"
    ), rf"\1{REDACTED}"),
    (re.compile(r"\b((?i:bearer|basic|token))(\s+)(?=[A-Za-z0-9._~+/=-]{0,4096}[0-9A-Z])"
                r"[A-Za-z0-9._~+/=-]{8,4096}"), rf"\1\2{REDACTED}"),
    (re.compile(rf"(?i)([?&]{_SECRET_WORD}=)(?!\[REDACTED\])[^&\s#\"']{{1,4096}}"),
     rf"\1{REDACTED}"),
    # JSON/YAML quoted values, honouring backslash escapes so an escaped
    # quote cannot end the match early and leak the tail.
    (re.compile(
        rf"(?i)(([\"']){_SECRET_WORD}\2\s*:\s*)([\"'])(?!\[REDACTED\])"
        r"(?:\\.|(?!\3)[^\\\n]){0,4096}\3"
    ), rf"\1\3{REDACTED}\3"),
    # CLI flags: --password X, --token=X, and redis-cli's -a X.
    (re.compile(
        r"(?i)(--(?:password|passwd|pass|secret|token|api-key|apikey)(?:\s+|=))"
        r"(?!\[REDACTED\])(\"[^\"\n]{0,4096}\"|'[^'\n]{0,4096}'|\S{1,4096})"
    ), rf"\1{REDACTED}"),
    (re.compile(r"(\bredis-cli\b[^\n]{0,256}?\s-a\s+)(?!\[REDACTED\])\S{1,4096}"),
     rf"\1{REDACTED}"),
    (re.compile(
        r"(?i)\b((?:with\s+)?(?:secret|password|token)\s+)([\"'])(?!\[REDACTED\])[^\"'\n]{6,4096}\2"
    ), rf"\1\2{REDACTED}\2"),
    (re.compile(
        rf"(?i)\b({_SECRET_WORD}\s*[=:]\s*)(?!\[REDACTED\]|variable is not set)"
        r"(\"[^\"\n]{0,4096}\"|'[^'\n]{0,4096}'|[^\s'\",;&]{1,4096})"
    ), rf"\1{REDACTED}"),
    (re.compile(
        r"\b(?:sk-[A-Za-z0-9_-]{16,4096}|gh[pousr]_[A-Za-z0-9]{20,255}|github_pat_[A-Za-z0-9_]{20,255}"
        r"|hf_[A-Za-z0-9]{20,255}|xox[abprs]-[A-Za-z0-9-]{10,255}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}"
        r"|eyJ[A-Za-z0-9_-]{8,4096}\.[A-Za-z0-9_-]{8,4096}\.[A-Za-z0-9_-]{8,4096})"
    ), REDACTED),
)


def is_secret_name(key: str) -> bool:
    return bool(_SECRET_NAME.search(key))


def _secret_values(mapping: dict[str, str]) -> set[str]:
    values: set[str] = set()
    for key, value in mapping.items():
        text = str(value or "").strip()
        if is_secret_name(key) and len(text) >= _MIN_SECRET_LEN and not _WORDLIKE.match(text):
            values.update({text, quote(text, safe="")})
    return values


class Redactor:
    """Best-effort secret scrubbing for text and nested values.

    Every mapping passed in contributes its secret-named values, so a key
    exported in the shell is scrubbed even when ``.env`` holds it blank.
    """

    def __init__(self, *envs: dict[str, str] | None) -> None:
        values: set[str] = set()
        for env in envs:
            values |= _secret_values(dict(env or {}))
        self._values = sorted(values, key=len, reverse=True)
        # Known values with no secret key word go before the patterns, so a
        # delimiter inside one (";", "&", a space) cannot split it. Values
        # holding a key word ("password") go only after the patterns, so they
        # cannot hide the key a pattern needs; their tail after a delimiter
        # can still leak. An early value inside a key-word value would split
        # that value apart, so it waits for the longest-first final pass.
        late = [v for v in self._values if _KEY_WORD.search(v)]
        self._early = [
            v for v in self._values
            if not _KEY_WORD.search(v) and not any(v in other for other in late)
        ]

    def text(self, value: str) -> str:
        # Terminal colour codes can sit inside a secret; drop them first.
        value = _ANSI.sub("", value)
        for secret in self._early:
            value = value.replace(secret, REDACTED)
        for pattern, replacement in _PATTERNS:
            value = pattern.sub(replacement, value)
        for secret in self._values:
            value = value.replace(secret, REDACTED)
        return value

    def value(self, value: Any, key: str = "") -> Any:
        if key and is_secret_name(key) and value not in (None, "", [], {}):
            return REDACTED
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {self.text(str(k)): self.value(v, str(k)) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.value(item) for item in value]
        return value

    def window(self, text: str, start: int) -> tuple[str, int]:
        """Redact while preserving the excluded source-head boundary."""
        text, start = replace_at_boundary(_ANSI, "", text, start)
        for secret in self._early:
            text, start = replace_at_boundary(re.compile(re.escape(secret)), REDACTED, text, start)
        for pattern, replacement in _PATTERNS:
            text, start = replace_at_boundary(pattern, replacement, text, start)
        for secret in self._values:
            text, start = replace_at_boundary(re.compile(re.escape(secret)), REDACTED, text, start)
        return text, start


@dataclass(frozen=True)
class BundleLimits:
    """Caps that keep collection bounded in size and wall time."""

    max_log_bytes: int = 256 * 1024
    max_field_chars: int = 8 * 1024
    max_seconds: float = 60.0
    max_bundle_bytes: int = 4 * 1024 * 1024


@dataclass(frozen=True)
class LogSource:
    name: str
    text: str | None = None
    path: Path | None = None
    snapshot: LogSnapshot | None = None


@dataclass(frozen=True)
class SupportBundle:
    """``body`` becomes bundle.json; each ``logs`` entry a logs/<name> file."""

    body: dict[str, Any]
    logs: dict[str, str]


@dataclass(frozen=True)
class BundleOptions:
    """What a caller adds to the doctor checks: context, logs and opt-ins."""

    context: dict[str, Any] = field(default_factory=dict)
    logs: tuple[LogSource, ...] = ()
    include_unlisted: bool = False
    limits: BundleLimits = field(default_factory=BundleLimits)


@dataclass
class BundleRequest:
    """Everything a bundle is built from, gathered by the caller."""

    env: dict[str, str]
    env_origins: dict[str, str] = field(default_factory=dict)
    env_file: Path | None = None
    checks: list[dict] = field(default_factory=list)
    logs: list[LogSource] = field(default_factory=list)
    context: dict[str, Any] = field(default_factory=dict)
    include_unlisted: bool = False
    limits: BundleLimits = field(default_factory=BundleLimits)
    notes: list[str] = field(default_factory=list)


# ─── collection ──────────────────────────────────────────────────────────


def _is_local_address(address: Any) -> bool:
    if not isinstance(address, tuple):  # AF_UNIX path (e.g. the Docker socket)
        return True
    host = str(address[0]).split("%", 1)[0]
    if host == "localhost":
        return True
    try:
        parsed = ipaddress.ip_address(host)
    except ValueError:
        return False
    mapped = getattr(parsed, "ipv4_mapped", None)
    return parsed.is_loopback or bool(mapped and mapped.is_loopback)


_OFFLINE_LOCK = threading.RLock()
_OFFLINE_USERS = 0
_OFFLINE_METHODS: tuple[tuple[str, Callable, Callable], ...] = ()
_OFFLINE_ACTIVE: threading.Event | None = None


def _install_offline_guard() -> tuple[
    tuple[tuple[str, Callable, Callable], ...], threading.Event
]:
    original_connect, original_connect_ex = socket.socket.connect, socket.socket.connect_ex
    active = threading.Event()
    active.set()

    def connect(sock: socket.socket, address: Any) -> Any:
        if active.is_set() and not _is_local_address(address):
            raise OSError(errno.ENETUNREACH,
                          f"support-bundle collection is offline; refused {address!r}")
        return original_connect(sock, address)

    def connect_ex(sock: socket.socket, address: Any) -> int:
        if active.is_set() and not _is_local_address(address):
            return errno.ENETUNREACH
        return original_connect_ex(sock, address)

    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
    return (("connect", original_connect, connect),
            ("connect_ex", original_connect_ex, connect_ex)), active


def _restore_offline_guard() -> None:
    # A newer wrapper may retain this generation's closures. Make them inert
    # when its final lease ends, even if the newer wrapper stays installed.
    if _OFFLINE_ACTIVE is not None:
        _OFFLINE_ACTIVE.clear()
    for name, original, guarded in _OFFLINE_METHODS:
        if getattr(socket.socket, name) is guarded:
            setattr(socket.socket, name, original)


@contextmanager
def offline() -> Iterator[None]:
    """Refuse Python socket connections that would leave this machine.

    Loopback and Unix sockets stay usable. The process-wide guard remains
    until every overlapping context exits, including a check worker that
    outlives its collection budget. Subprocesses and DNS are not covered.
    """
    global _OFFLINE_USERS, _OFFLINE_METHODS, _OFFLINE_ACTIVE
    with _OFFLINE_LOCK:
        if _OFFLINE_USERS == 0:
            _OFFLINE_METHODS, _OFFLINE_ACTIVE = _install_offline_guard()
        _OFFLINE_USERS += 1
    try:
        yield
    finally:
        with _OFFLINE_LOCK:
            _OFFLINE_USERS -= 1
            if _OFFLINE_USERS == 0:
                _restore_offline_guard()
                _OFFLINE_METHODS = ()
                _OFFLINE_ACTIVE = None


def check_id(check: Callable) -> str:
    """The id a check reports, for a check that never returned one."""
    explicit = getattr(check, "doctor_id", None)
    if explicit:
        return str(explicit)
    name = getattr(check, "__name__", "check")
    return name.removeprefix("_doctor_check_").replace("_", "-")


def _unavailable(check: Callable, reason: str) -> dict:
    return {"id": check_id(check), "status": "unavailable", "message": reason, "details": {}}


def _run_one(check: Callable, argument: Any, timeout: float) -> dict:
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            with offline():
                box["result"] = check(argument)
        except BaseException as exc:  # noqa: BLE001 - recorded, never raised
            box["error"] = exc

    worker = threading.Thread(target=target, name=f"bundle-{check_id(check)}", daemon=True)
    worker.start()
    worker.join(max(timeout, 0.0))
    if worker.is_alive():
        return _unavailable(check, f"did not finish within the {timeout:.0f}s left of the budget")
    if "error" in box:
        error = box["error"]
        return _unavailable(check, f"could not run: {type(error).__name__}: {error}")
    return box["result"]


def run_checks(
    checks: Iterable[Callable], argument: Any, limits: BundleLimits,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[list[dict], list[str]]:
    """Run each check offline inside one wall-time budget.

    A check that raises, hangs past the budget, or never starts because the
    budget is spent is recorded as ``unavailable``, never dropped.
    """
    deadline = clock() + limits.max_seconds
    results: list[dict] = []
    notes: list[str] = []
    with offline():
        for check in checks:
            left = deadline - clock()
            if left <= 0:
                results.append(_unavailable(check, "not run: the collection time budget was spent"))
                continue
            results.append(_run_one(check, argument, left))
    skipped = [r["id"] for r in results if r["message"].startswith("not run:")]
    if skipped:
        notes.append(
            f"time budget of {limits.max_seconds:.0f}s reached; "
            f"{len(skipped)} check(s) not run: {', '.join(skipped)}"
        )
    return results, notes


# ─── building ────────────────────────────────────────────────────────────


def _listed(key: str) -> bool:
    return any(pattern.match(key) for pattern in CONFIG_KEY_PATTERNS)


#: Manifest fields that set a key outside ``env.values``. A start rewrites
#: these keys from the field, so the action must name it.
_MANIFEST_FIELDS = {
    "PROJECT_NAME": "project_name",
    "BACKEND_PLUGINS_DIR": "backend_plugins",
    "COMFYUI_CUSTOM_MODELS_FILE": "model_sidecars.comfyui",
    "COMFYUI_CUSTOM_NODES_FILE": "custom_nodes.comfyui",
    "OLLAMA_CUSTOM_MODELS": "model_sidecars.ollama",
    "OLLAMA_CUSTOM_MODEL_PRICES": "model_sidecars.ollama",
    "BLENDER_MCP_INSTANCES": "blender_mcp.instances",
}


def _action(key: str, origin: str, env_file: Path | None) -> str:
    if origin.endswith((".yml", ".yaml")):
        field_name = _MANIFEST_FIELDS.get(key, f"env.values.{key}")
        return (f"Change `{field_name}` in {origin}. Every start writes the manifest's "
                "values into .env, so an edit to .env alone does not stick.")
    if origin == "default":
        return f"Set {key} in .env; it currently takes the .env.example default."
    if env_file is not None and origin == str(env_file):
        return f"Change {key} in {origin} (or pass the matching ./start.sh flag), then restart."
    return (f"Change {key} in {origin}, the env file that sets it; it is applied "
            "over .env on every start.")


def _origin(key: str, request: BundleRequest, file_keys: set[str]) -> str:
    if key in request.env_origins:
        return request.env_origins[key]
    if request.env_file is not None and key in file_keys:
        return str(request.env_file)
    return "default"


def _file_keys(env_file: Path | None) -> set[str]:
    if env_file is None or not env_file.is_file():
        return set()
    keys = set()
    for line in env_lines(env_file.read_text(encoding="utf-8-sig", errors="replace")):
        prefix, sep, _ = line.partition("=")
        if not sep:
            continue
        try:
            # Discover keys with the reader's grammar, without re-decoding
            # secret values or repeating its Compose-reference warnings.
            assignment = decode_env_assignment(prefix + "=", origin=str(env_file))
        except ValueError:
            continue
        if assignment is not None:
            keys.add(assignment[0])
    return keys


def config_entries(request: BundleRequest, redactor: Redactor) -> tuple[list[dict], int]:
    file_keys = _file_keys(request.env_file)
    entries, omitted = [], 0
    for key in sorted(request.env):
        if not (_listed(key) or request.include_unlisted):
            omitted += 1
            continue
        origin = _origin(key, request, file_keys)
        entries.append({
            "key": redactor.text(key),
            "value": redactor.value(str(request.env[key]), key),
            "origin": redactor.text(origin),
            "action": redactor.text(_action(key, origin, request.env_file)),
        })
    return entries, omitted


def _related(check: dict, entries: list[dict]) -> list[dict]:
    text = f"{check.get('message', '')} {json.dumps(check.get('details') or {}, default=str)}"
    return [entry for entry in entries if re.search(rf"(?<!\w){re.escape(entry['key'])}(?!\w)", text)]


def _check_entry(check: dict, request: BundleRequest, redactor: Redactor) -> dict:
    status = str(check.get("status", "unavailable"))
    entry = {name: redactor.value(check.get(name, "")) for name in CHECK_FIELDS}
    entry["available"] = status not in ("skipped", "unavailable")
    if request.include_unlisted:
        entry["details"] = redactor.value(check.get("details") or {})
    return entry


def _clip(value: Any, limit: int, notes: list[str], where: str) -> Any:
    if isinstance(value, str) and len(value) > limit:
        notes.append(f"{where}: cut to {limit} of {len(value)} characters")
        return value[:limit] + " … [truncated]"
    if isinstance(value, dict):
        return {k: _clip(v, limit, notes, f"{where}.{k}") for k, v in value.items()}
    if isinstance(value, list):
        return [_clip(v, limit, notes, f"{where}[{i}]") for i, v in enumerate(value)]
    return value


def _findings(raw_checks: list[dict], checks: list[dict], config: list[dict]) -> list[dict]:
    """Failing and warning checks, each with the configuration it names."""
    return [
        {**entry, "keys": _related(raw, config)}
        for raw, entry in zip(raw_checks, checks)
        if entry["status"] in ("fail", "warn")
    ]


def _omitted(request: BundleRequest, config_keys: int, checks: int) -> dict[str, Any]:
    if request.include_unlisted:
        return {"config_keys": 0, "check_details": 0, "opt_in": None}
    return {"config_keys": config_keys, "check_details": checks, "opt_in": "--include-unlisted"}


def _log_section(request: BundleRequest, redactor: Redactor) -> tuple[list[dict], list[str]]:
    logs = [log_entry(source, request.limits, redactor) for source in request.logs]
    # Redaction and archive sanitization can collapse distinct log labels.
    used = set()
    for log in logs:
        name = _safe_name(log["name"])
        candidate, suffix = name, 1
        while candidate in used:
            suffix += 1
            candidate = f"{name}.{suffix}"
        log["name"] = candidate
        used.add(candidate)
    notes = [_log_note(log) for log in logs if log.get("truncated")]
    return logs, notes


def _log_note(log):
    if not log.get("available"):
        return f"log {log['name']}: safety/source omission: {log['error']}"
    note = f"log {log['name']}: kept the last {log['kept_bytes']} exported bytes; retained source had {log['original_bytes']} bytes"
    if log.get("history_omitted"):
        note += "; earlier session history omitted"
    if log.get("source_head_cut"):
        note += "; source cutoff and unsafe leading context omitted"
    return note


def _timestamp(now: datetime.datetime | None) -> str:
    moment = now or datetime.datetime.now(datetime.timezone.utc)
    return moment.isoformat(timespec="seconds")


def build_bundle(request: BundleRequest, *, now: datetime.datetime | None = None) -> SupportBundle:
    """Assemble the redacted bundle. Secrets known to the process environment
    are scrubbed as well as those in ``request.env``."""
    redactor = Redactor(dict(os.environ), request.env)
    notes = [redactor.text(note) for note in request.notes]
    config, omitted_keys = config_entries(request, redactor)
    checks = [_check_entry(check, request, redactor) for check in request.checks]
    logs, log_notes = _log_section(request, redactor)
    notes += log_notes
    bundle = {
        "schema": SCHEMA_VERSION,
        "generated_at": _timestamp(now),
        "redaction": "best-effort; review the preview before sharing",
        "context": redactor.value(request.context),
        "host": {"system": platform.system(), "machine": platform.machine(),
                 "python": platform.python_version()},
        "ok": not any(check["status"] in ("fail", "unavailable") for check in checks),
        "checks": checks,
        "findings": _findings(redactor.value(request.checks), checks, config),
        "config": config,
        "omitted": _omitted(request, omitted_keys, len(checks)),
        "allowlist": ALLOWLIST,
        "logs": [{k: v for k, v in log.items() if k != "text"} for log in logs],
    }
    bundle = _clip(bundle, request.limits.max_field_chars, notes, "bundle")
    bundle["truncation"] = [redactor.text(note) for note in notes]
    texts = {log["name"]: log["text"] for log in logs if log.get("available")}
    return _enforce_bundle_limit(SupportBundle(body=bundle, logs=texts), request.limits.max_bundle_bytes)


def _enforce_bundle_limit(bundle, limit):
    """Account exact final member payloads before preview or archive writing."""
    while (size := sum(len(data) for _name, data in _members(bundle))) > limit:
        name = next((name for name, text in bundle.logs.items() if text), None)
        if name is None:
            raise ValueError("support bundle diagnostic metadata exceeds aggregate member byte limit")
        old = bundle.logs[name]
        bundle.logs[name] = tail_text(old, max(0, len(old.encode("utf-8")) - (size - limit)))
        entry = next(log for log in bundle.body["logs"] if log["name"] == name)
        entry.update(kept_bytes=len(bundle.logs[name].encode("utf-8")), truncated=True,
                     aggregate_truncated=True)
        note = f"log {name}: truncated to fit aggregate member byte limit of {limit} bytes"
        if note not in bundle.body["truncation"]:
            bundle.body["truncation"].append(note)
    return bundle


# ─── preview + archive ───────────────────────────────────────────────────


def _members(bundle: SupportBundle) -> list[tuple[str, bytes]]:
    members = [(f"{ARCHIVE_ROOT}/bundle.json",
                (json.dumps(bundle.body, indent=2, sort_keys=True) + "\n").encode("utf-8"))]
    for name, text in sorted(bundle.logs.items()):
        members.append((f"{ARCHIVE_ROOT}/logs/{_safe_name(name)}", text.encode("utf-8")))
    return members


def _safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name) or "log"


def preview_lines(bundle: SupportBundle, log_lines: int | None = None) -> list[str]:
    """Every file the archive will hold, shown before it is written.

    ``bundle.json`` is always shown in full. ``log_lines`` limits each log
    excerpt to its first and last ``log_lines`` lines, for a surface (the
    Textual log pane) that already shows the log being excerpted.
    """
    lines = [f"Support bundle preview ({bundle.body['schema']}): the archive will "
             "contain exactly these files."]
    for name, data in _members(bundle):
        lines.append(f"── {name} ({len(data)} bytes) ──")
        lines.extend(_preview_body(name, data.decode("utf-8").splitlines(), log_lines))
    lines.append("── end of preview ── Redaction is best-effort: read it before you share the file.")
    return lines


def _preview_body(name: str, body: list[str], log_lines: int | None) -> list[str]:
    if log_lines is None or name.endswith("bundle.json") or len(body) <= 2 * log_lines:
        return body
    hidden = len(body) - 2 * log_lines
    return [*body[:log_lines], f"… {hidden} more redacted lines, as shown in the log pane …",
            *body[-log_lines:]]


def archive_bytes(bundle: SupportBundle) -> bytes:
    """Deterministic ``.tar.gz``: no user, host, or original file names."""
    stamp = int(datetime.datetime.fromisoformat(bundle.body["generated_at"]).timestamp())
    raw = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=stamp) as zipped:
        with tarfile.open(fileobj=zipped, mode="w", format=tarfile.PAX_FORMAT) as tar:
            for name, data in _members(bundle):
                info = tarfile.TarInfo(name)
                info.size, info.mtime, info.mode = len(data), stamp, 0o600
                info.uid = info.gid = 0
                info.uname = info.gname = "atlas"
                tar.addfile(info, io.BytesIO(data))
    return raw.getvalue()


def export(
    bundle: SupportBundle, destination: Path, echo: Callable[[str], None],
    log_lines: int | None = None,
) -> Path:
    """Show the preview through ``echo``, then write the archive."""
    for line in preview_lines(bundle, log_lines):
        echo(line)
    path = write_bundle(bundle, destination)
    echo(
        f"📦 Wrote support bundle {path} ({path.stat().st_size} bytes, owner-only). "
        "Nothing was sent anywhere; attach it yourself after reading the preview."
    )
    return path


def write_bundle(bundle: SupportBundle, destination: Path) -> Path:
    """Write the archive owner-only, replacing ``destination`` atomically.

    Only the parent directory is resolved: a symlink at ``destination`` is
    replaced by the archive, never written through to its target."""
    requested = Path(destination).expanduser()
    path = requested.parent.resolve() / requested.name
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(archive_bytes(bundle))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return path


# ─── --no-tui transcript ─────────────────────────────────────────────────


class Transcript:
    """Bounded tail of what the linear flow printed, for its bundle log.

    Output still reaches the terminal unchanged; this only keeps the last
    ``max_bytes`` of it. Subprocess output written straight to the terminal
    file descriptors (for example Docker Compose progress) is not seen.
    """

    def __init__(self, max_bytes: int = 1024 * 1024) -> None:
        self.max_bytes = max_bytes
        self._chunks: list[str] = []
        self._size = 0
        self._lock = threading.Lock()

    def write(self, text: str) -> None:
        with self._lock:
            self._chunks.append(text)
            self._size += len(text)
            while self._size > self.max_bytes and len(self._chunks) > 1:
                self._size -= len(self._chunks.pop(0))

    def text(self) -> str:
        with self._lock:
            return "".join(self._chunks)[-self.max_bytes:]

    @contextmanager
    def capture(self) -> Iterator["Transcript"]:
        import sys

        streams = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = (_Tee(stream, self) for stream in streams)
        try:
            yield self
        finally:
            sys.stdout, sys.stderr = streams


class _Tee:
    def __init__(self, stream: Any, sink: Transcript) -> None:
        self._stream = stream
        self._sink = sink

    def write(self, text: Any) -> int:
        if isinstance(text, str):  # a bytes probe (click) is passed through only
            self._sink.write(text)
        return self._stream.write(text)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)
