"""Saved setup drafts for the setup wizard (#1199).

A draft holds the answers the operator committed, so an interrupted setup can
resume. It never touches ``.env``. Secret answers are left out and re-prompted.
A draft saved against a different ``.env`` is refused, not applied.

Pure data: this module imports no ``textual``, ``vmx`` or ``ui`` code
(see ``tests/test_wizard_layer_boundaries.py``). Steps are read by attribute.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from core.support_bundle import is_secret_name
from utils.atomic_write import atomic_replace_text

DRAFT_NAME = ".atlas-wizard-draft.json"
SCHEMA_VERSION = 1


@dataclass(frozen=True)
class DraftResult:
    """``status`` is ``none`` (no draft), ``ok`` (apply it) or ``refused``."""

    status: str
    reason: str = ""
    selections: dict = field(default_factory=dict)
    created_at: str = ""


@dataclass(frozen=True)
class DraftTarget:
    """Where a draft lives and which ``.env`` it describes."""

    root: Path
    env_file: str
    env: dict


def draft_path(root: str | Path) -> Path:
    return Path(root) / DRAFT_NAME


def env_fingerprint(env: dict[str, str]) -> str:
    """SHA-256 over sorted ``KEY=value`` lines, secret keys excluded."""
    lines = sorted(f"{key}={value}" for key, value in env.items() if not is_secret_name(key))
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def _revision(root: str | Path) -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(root),
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else "unknown"


def _is_secret_answer(title: str, step) -> bool:
    if step is not None and getattr(step, "kind", "") == "secret":
        return True
    return is_secret_name(title.replace(" ", "_"))


def save_draft(target: DraftTarget, selections: dict, steps) -> Path:
    """Write the committed, non-secret answers to the draft. ``.env`` is untouched."""
    by_title = {getattr(step, "title", ""): step for step in steps}
    kept = {
        title: value
        for title, value in selections.items()
        if not _is_secret_answer(title, by_title.get(title))
    }
    payload = {
        "schema_version": SCHEMA_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "atlas_revision": _revision(target.root),
        "env_file": str(target.env_file),
        "env_fingerprint": env_fingerprint(target.env),
        "selections": kept,
    }
    path = draft_path(target.root)
    atomic_replace_text(path, json.dumps(payload, indent=2, sort_keys=True) + "\n", mode=0o600)
    return path


def load_draft(root, env_file, env) -> DraftResult:
    path = draft_path(root)
    if not path.exists():
        return DraftResult(status="none")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return DraftResult(status="refused", reason="the saved setup draft is unreadable")
    if not isinstance(data, dict):
        return DraftResult(status="refused", reason="the saved setup draft is malformed")
    version = data.get("schema_version")
    if version != SCHEMA_VERSION:
        return DraftResult(
            status="refused",
            reason=f"the saved setup draft has schema version {version!r}; this Atlas reads {SCHEMA_VERSION}",
        )
    if data.get("env_file") != str(env_file):
        return DraftResult(status="refused", reason="the saved setup draft was made for a different env file")
    if data.get("env_fingerprint") != env_fingerprint(env):
        return DraftResult(
            status="refused",
            reason="the .env changed after the draft was saved, so the draft is not applied",
        )
    selections = data.get("selections")
    if not isinstance(selections, dict):
        return DraftResult(status="refused", reason="the saved setup draft has no selections")
    return DraftResult(status="ok", selections=dict(selections), created_at=str(data.get("created_at", "")))


def delete_draft(root) -> None:
    draft_path(root).unlink(missing_ok=True)


def revalidate(steps, selections: dict) -> tuple[dict, list[str]]:
    """Keep answers the current manifests still offer. Return ``(kept, dropped_titles)``.

    An ``options`` answer is kept only when its value is still one of the step's
    options. A step that no longer exists drops its answer. Other kinds are kept.
    """
    by_title = {getattr(step, "title", ""): step for step in steps}
    kept: dict = {}
    dropped: list[str] = []
    for title, value in selections.items():
        step = by_title.get(title)
        if step is None:
            dropped.append(title)
            continue
        if getattr(step, "kind", "options") == "options":
            offered = {getattr(option, "value", None) for option in (getattr(step, "options", None) or [])}
            if value not in offered:
                dropped.append(title)
                continue
        kept[title] = value
    return kept, dropped


def save_from_config(config, selections, steps) -> Path:
    """``save_draft`` for a config parser: the wizard's own root and ``.env``."""
    target = DraftTarget(Path(config.root_dir), str(config.env_file_path), config.parse_env_file())
    return save_draft(target, selections, steps)


def discard_from_config(config) -> None:
    """Delete the draft after its answers are applied. A missing draft is fine."""
    delete_draft(config.root_dir)


def first_unanswered_index(steps, selections: dict, should_skip) -> int:
    """Resume point: the first step with no answer that ``should_skip`` keeps.

    ``should_skip(index)`` is the wizard's own skip predicate. If every step is
    answered or skipped, the last step is the resume point.
    """
    for index, step in enumerate(steps):
        if getattr(step, "title", None) not in selections and not should_skip(index):
            return index
    return max(len(steps) - 1, 0)


def resume_saved_draft(config_parser, steps, *, pinned_titles: frozenset[str]) -> dict | None:
    """Offer to resume a saved setup draft before the TUI starts (#1199).

    A refused draft is reported and not applied. A declined draft is deleted.
    Answers the CLI already pinned (``--track``, ``--profile``) are dropped, and so
    are answers the current manifests no longer offer. Without a terminal, the
    draft is kept and the setup starts fresh.
    """
    import sys

    root = config_parser.root_dir
    result = load_draft(root, config_parser.env_file_path, config_parser.parse_env_file())
    if result.status == "none":
        return None
    if result.status == "refused":
        print(f"Setup draft not used: {result.reason}")
        return None
    if not sys.stdin.isatty():
        return None
    answer = input(f"Resume saved setup from {result.created_at}? [Y/n] ").strip().lower()
    if answer in ("n", "no"):
        delete_draft(root)
        return None
    offered = {title: value for title, value in result.selections.items() if title not in pinned_titles}
    kept, dropped = revalidate(steps, offered)
    for title in dropped:
        print(f"Dropped saved answer no longer offered: {title}")
    return kept or None
