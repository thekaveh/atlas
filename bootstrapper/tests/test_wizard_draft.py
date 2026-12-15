"""Setup drafts for the wizard (#1199): save, resume, revalidate, refuse, delete.

Each test uses a tmp_path root, so the developer's real draft is never touched.
"""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from core.wizard_draft import (
    DRAFT_NAME,
    DraftTarget,
    SCHEMA_VERSION,
    delete_draft,
    draft_path,
    first_unanswered_index,
    load_draft,
    revalidate,
    save_draft,
)

REPO = Path(__file__).resolve().parents[2]
TRACK = "Track  ·  pick your workload"


@dataclass
class _Option:
    value: str


@dataclass
class _Step:
    title: str
    kind: str = "options"
    options: list = field(default_factory=list)


STEPS = [
    _Step(TRACK, options=[_Option("gen-ai-rag"), _Option("all")]),
    _Step("LLM engine", options=[_Option("container"), _Option("localhost")]),
    _Step("OpenAI API key", kind="secret"),
    _Step("Base port", kind="text"),
]
SELECTIONS = {
    TRACK: "gen-ai-rag",
    "LLM engine": "localhost",
    "OpenAI API key": "sk-live-secret-value",
    "Base port": "63000",
}
ENV = {"PROJECT_NAME": "atlas", "LLM_SOURCE": "container"}


def _env_file(root: Path) -> Path:
    env = root / ".env"
    env.write_text("PROJECT_NAME=atlas\nLLM_SOURCE=container\n", encoding="utf-8")
    return env


def test_save_exit_leaves_env_byte_identical(tmp_path: Path) -> None:
    env_file = _env_file(tmp_path)
    before = env_file.read_bytes()
    save_draft(DraftTarget(tmp_path, str(env_file), ENV), SELECTIONS, STEPS)
    assert draft_path(tmp_path).exists()
    assert env_file.read_bytes() == before


def test_restore_gives_the_same_selections_without_secrets(tmp_path: Path) -> None:
    env_file = _env_file(tmp_path)
    save_draft(DraftTarget(tmp_path, str(env_file), ENV), SELECTIONS, STEPS)
    loaded = load_draft(tmp_path, env_file, ENV)
    assert loaded.status == "ok"
    kept, dropped = revalidate(STEPS, loaded.selections)
    assert dropped == []
    expected = {title: value for title, value in SELECTIONS.items() if title != "OpenAI API key"}
    assert kept == expected
    assert "OpenAI API key" not in kept


def test_revalidate_drops_only_the_removed_option_and_resumes_there(tmp_path: Path) -> None:
    saved = dict(SELECTIONS)
    manifest_now = [
        _Step(TRACK, options=[_Option("gen-ai-rag"), _Option("all")]),
        _Step("LLM engine", options=[_Option("container")]),  # "localhost" was removed
        _Step("OpenAI API key", kind="secret"),
        _Step("Base port", kind="text"),
    ]
    kept, dropped = revalidate(manifest_now, saved)
    assert dropped == ["LLM engine"]
    assert "LLM engine" not in kept
    assert kept[TRACK] == "gen-ai-rag"
    assert first_unanswered_index(manifest_now, kept, lambda index: False) == 1


def test_no_secret_value_appears_in_the_draft_bytes(tmp_path: Path) -> None:
    env_file = _env_file(tmp_path)
    save_draft(DraftTarget(tmp_path, str(env_file), ENV), SELECTIONS, STEPS)
    raw = draft_path(tmp_path).read_bytes()
    assert b"sk-live-secret-value" not in raw
    assert b"OpenAI API key" not in raw
    assert json.loads(raw)["selections"][TRACK] == "gen-ai-rag"


def test_delete_removes_the_draft_and_leaves_env_unchanged(tmp_path: Path) -> None:
    env_file = _env_file(tmp_path)
    before = env_file.read_bytes()
    save_draft(DraftTarget(tmp_path, str(env_file), ENV), SELECTIONS, STEPS)
    delete_draft(tmp_path)
    assert not draft_path(tmp_path).exists()
    assert load_draft(tmp_path, env_file, ENV).status == "none"
    assert env_file.read_bytes() == before


def test_a_draft_with_another_schema_version_is_refused(tmp_path: Path) -> None:
    env_file = _env_file(tmp_path)
    payload = {"schema_version": SCHEMA_VERSION + 98, "env_file": str(env_file),
               "env_fingerprint": "x", "selections": {}}
    draft_path(tmp_path).write_text(json.dumps(payload), encoding="utf-8")
    result = load_draft(tmp_path, env_file, ENV)
    assert result.status == "refused"
    assert f"schema version {SCHEMA_VERSION + 98}" in result.reason


def test_a_draft_saved_before_an_env_change_is_refused_and_env_is_untouched(tmp_path: Path) -> None:
    env_file = _env_file(tmp_path)
    save_draft(DraftTarget(tmp_path, str(env_file), ENV), SELECTIONS, STEPS)
    changed = dict(ENV, LLM_SOURCE="localhost")
    before = env_file.read_bytes()
    result = load_draft(tmp_path, env_file, changed)
    assert result.status == "refused"
    assert "changed" in result.reason
    assert result.selections == {}
    assert env_file.read_bytes() == before


def test_draft_file_is_owner_only_and_git_ignored(tmp_path: Path) -> None:
    env_file = _env_file(tmp_path)
    save_draft(DraftTarget(tmp_path, str(env_file), ENV), SELECTIONS, STEPS)
    assert draft_path(tmp_path).stat().st_mode & 0o777 == 0o600
    assert DRAFT_NAME == ".atlas-wizard-draft.json"
    out = subprocess.run(
        ["git", "-C", str(REPO), "check-ignore", DRAFT_NAME],
        capture_output=True, text=True, check=False,
    )
    assert out.stdout.strip() == DRAFT_NAME, out.stderr


@pytest.mark.parametrize("name", ["alpha", "beta"])
def test_save_is_idempotent_for_the_same_answers(tmp_path: Path, name: str) -> None:
    env_file = _env_file(tmp_path)
    save_draft(DraftTarget(tmp_path, str(env_file), ENV), SELECTIONS, STEPS)
    first = json.loads(draft_path(tmp_path).read_text(encoding="utf-8"))["selections"]
    save_draft(DraftTarget(tmp_path, str(env_file), ENV), SELECTIONS, STEPS)
    second = json.loads(draft_path(tmp_path).read_text(encoding="utf-8"))["selections"]
    assert first == second == {k: v for k, v in SELECTIONS.items() if k != "OpenAI API key"}


def test_restore_gives_equal_selections_on_a_fresh_wizard_screen(tmp_path: Path) -> None:
    from ui.textual.screens.wizard_screen import WizardScreen
    from ui.textual.widgets.prompt_panel import PromptStep

    env_file = _env_file(tmp_path)
    save_draft(DraftTarget(tmp_path, str(env_file), ENV), SELECTIONS, STEPS)
    loaded = load_draft(tmp_path, env_file, ENV)
    assert loaded.status == "ok"
    from ui.textual.widgets.prompt_panel import PromptOption

    offered = {
        TRACK: [PromptOption(value="gen-ai-rag", label="RAG"), PromptOption(value="all", label="All")],
        "LLM engine": [PromptOption(value="localhost", label="Local"),
                       PromptOption(value="container", label="Container")],
    }
    real_steps = [
        PromptStep(title=title, step_index=index, step_total=4, heading=title,
                   options=offered.get(title, []),
                   kind="text" if title == "Base port" else ("secret" if "API key" in title else "options"))
        for index, title in enumerate([TRACK, "LLM engine", "OpenAI API key", "Base port"])
    ]
    kept, dropped = revalidate(real_steps, loaded.selections)
    screen = WizardScreen(steps=real_steps, services=[], resumed_selections=kept)
    expected = {title: value for title, value in SELECTIONS.items() if title != "OpenAI API key"}
    assert screen._selections == expected
    assert screen._pinned_selections == frozenset()


class _Config:
    def __init__(self, root: Path, env_file: Path, env: dict) -> None:
        self.root_dir = root
        self.env_file_path = env_file
        self._env = env

    def parse_env_file(self) -> dict:
        return dict(self._env)


def _terminal(monkeypatch, answer: str) -> None:
    import builtins
    import sys

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(builtins, "input", lambda _prompt="": answer)


def test_declining_the_resume_prompt_deletes_the_draft_and_leaves_env_unchanged(tmp_path, monkeypatch) -> None:
    from core.wizard_draft import resume_saved_draft

    env_file = _env_file(tmp_path)
    save_draft(DraftTarget(tmp_path, str(env_file), ENV), SELECTIONS, STEPS)
    before = env_file.read_bytes()
    _terminal(monkeypatch, "n")
    config = _Config(tmp_path, env_file, ENV)
    assert resume_saved_draft(config, STEPS, pinned_titles=frozenset()) is None
    assert not draft_path(tmp_path).exists()
    assert env_file.read_bytes() == before


def test_accepting_the_resume_prompt_drops_pinned_answers(tmp_path, monkeypatch, capsys) -> None:
    from core.wizard_draft import resume_saved_draft

    env_file = _env_file(tmp_path)
    save_draft(DraftTarget(tmp_path, str(env_file), ENV), SELECTIONS, STEPS)
    _terminal(monkeypatch, "y")
    config = _Config(tmp_path, env_file, ENV)
    resumed = resume_saved_draft(config, STEPS, pinned_titles=frozenset({TRACK}))
    assert TRACK not in (resumed or {})
    assert (resumed or {}).get("LLM engine") == "localhost"
    assert draft_path(tmp_path).exists()


def test_a_refused_draft_is_reported_and_not_applied(tmp_path, monkeypatch, capsys) -> None:
    from core.wizard_draft import resume_saved_draft

    env_file = _env_file(tmp_path)
    save_draft(DraftTarget(tmp_path, str(env_file), ENV), SELECTIONS, STEPS)
    config = _Config(tmp_path, env_file, dict(ENV, LLM_SOURCE="localhost"))
    assert resume_saved_draft(config, STEPS, pinned_titles=frozenset()) is None
    assert "changed" in capsys.readouterr().out
