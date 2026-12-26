"""Contracts for the local corpus watcher (#1204). Runs offline with a fake clock."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import urllib.request

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "examples/rag-watch/watch.py"
TIMING = SimpleNamespace(interval=5, debounce=10, min_submit_interval=60)


@pytest.fixture
def watch(monkeypatch):
    spec = importlib.util.spec_from_file_location("rag_watch_example", SOURCE)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "rag_watch_example", module)  # dataclasses look it up
    spec.loader.exec_module(module)

    def no_network(*_args, **_kwargs):
        raise AssertionError("the test must not open a connection")

    monkeypatch.setattr(urllib.request, "urlopen", no_network)
    return module


class _Backend:
    def __init__(self, pages=((),), answer=None):
        self.pages = [list(page) for page in pages]
        self.answer = answer or (202, {"ingestion_id": "ing-1", "job_id": "job-1", "status": "pending"}, {})
        self.submits = []
        self.reads = []

    def __call__(self, method, path, body=None):
        if method == "POST":
            self.submits.append((path, body))
            return self.answer
        self.reads.append(path)
        index = int(path.partition("cursor=")[2] or 0)
        cursor = str(index + 1) if index + 1 < len(self.pages) else ""
        return 200, self.pages[index], {"X-Atlas-Next-Cursor": cursor}


@pytest.fixture
def setup(watch, tmp_path):
    source, corpus = tmp_path / "notes", tmp_path / "corpus-root" / "notes"
    source.mkdir()
    corpus.parent.mkdir()
    (source / "a.md").write_text("alpha")
    (source / "sub").mkdir()
    (source / "sub" / "b.md").write_text("beta")

    def config(**changes):
        return watch.Config(source, corpus, "notes", tmp_path / "state.json", **changes)

    return SimpleNamespace(source=source, corpus=corpus, config=config, state=tmp_path / "state.json")


def _mirror(setup):
    return {p.relative_to(setup.corpus).as_posix(): p.read_text() for p in setup.corpus.rglob("*") if p.is_file()}


def test_first_pass_mirrors_and_submits_once(watch, setup):
    backend = _Backend()
    assert watch.sync(setup.config(), backend) == "submitted"
    assert _mirror(setup) == {"a.md": "alpha", "sub/b.md": "beta"}
    assert backend.submits == [("/api/rag/ingestions", {"profile": "notes"})]
    assert os.listdir(setup.corpus.parent) == ["notes"]  # no temporary folder is left


def test_unchanged_folder_makes_no_submit_and_no_mirror_write(watch, setup):
    watch.sync(setup.config(), _Backend())
    before = {p: p.stat().st_mtime_ns for p in setup.corpus.rglob("*")}
    backend = _Backend()
    assert watch.sync(setup.config(), backend) == "unchanged"
    assert (backend.submits, backend.reads) == ([], [])
    assert {p: p.stat().st_mtime_ns for p in setup.corpus.rglob("*")} == before


def test_an_update_is_mirrored_and_submitted(watch, setup, capsys):
    watch.sync(setup.config(), _Backend())
    (setup.source / "a.md").write_text("alpha 2")
    (setup.source / "c.md").write_text("gamma")
    backend = _Backend()
    assert watch.sync(setup.config(), backend) == "submitted"
    assert _mirror(setup)["a.md"] == "alpha 2" and len(backend.submits) == 1
    assert "+ c.md\n~ a.md\n" in capsys.readouterr().out


def test_plan_writes_nothing_and_needs_no_backend(watch, setup, capsys, monkeypatch):
    monkeypatch.delenv("ATLAS_BACKEND_TOKEN", raising=False)
    args = ["plan", "--source", str(setup.source), "--corpus-dir", str(setup.corpus),
            "--profile", "notes", "--state", str(setup.state)]
    assert watch.main(args) == 0
    assert capsys.readouterr().out == "+ a.md\n+ sub/b.md\n"
    assert not setup.corpus.exists() and not setup.state.exists()


def test_delete_keep_previews_the_effect_and_keeps_the_mirror(watch, setup, capsys):
    watch.sync(setup.config(), _Backend())
    (setup.source / "a.md").unlink()
    capsys.readouterr()
    watch.sync(setup.config(), _Backend(), preview=True)
    assert capsys.readouterr().out == "- a.md  [stays in the mirror and stays searchable (--on-delete keep)]\n"
    backend = _Backend()
    assert watch.sync(setup.config(), backend) == "unchanged"
    assert "a.md" in _mirror(setup) and backend.submits == []


def test_delete_apply_removes_the_mirror_copy_and_submits(watch, setup, capsys):
    watch.sync(setup.config(), _Backend())
    (setup.source / "a.md").unlink()
    backend = _Backend()
    assert watch.sync(setup.config(on_delete="apply"), backend) == "submitted"
    assert _mirror(setup) == {"sub/b.md": "beta"} and len(backend.submits) == 1
    assert "removes it from Weaviate and LightRAG" in capsys.readouterr().out


SECRETS = (".git/config", ".env", ".env.local", ".ENV", "deploy.pem", "tls/server.key", "id_rsa", "id_rsa.pub",
           "web/node_modules/x/readme.md", "__pycache__/x.pyc", "draft.tmp", ".a.md.swp", ".DS_Store",
           ".env.d/prod.md", ".rag-watch-state.json")


def test_excluded_files_never_reach_the_mirror(watch, setup):
    for name in SECRETS:
        path = setup.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("secret")
    outside = setup.source.parent / "outside.md"
    outside.write_text("secret")
    (setup.source / "link.md").symlink_to(outside)
    (setup.source / "linked").symlink_to(setup.source.parent, target_is_directory=True)
    watch.sync(setup.config(include=("*",)), _Backend())
    assert _mirror(setup) == {"a.md": "alpha", "sub/b.md": "beta"}
    assert not any(watch._wanted(name, ("*",), ()) for name in SECRETS)


def test_excluded_later_also_leaves_the_mirror(watch, setup):
    """`keep` protects a deleted source, not a file that must not be ingested."""
    watch.sync(setup.config(), _Backend())
    backend = _Backend()
    assert watch.sync(setup.config(exclude=("sub/",)), backend) == "submitted"
    assert _mirror(setup) == {"a.md": "alpha"} and len(backend.submits) == 1


def test_include_limits_the_files(watch, setup):
    (setup.source / "data.csv").write_text("1,2")
    assert set(watch.scan(setup.source, ("*.md",))) == {"a.md", "sub/b.md"}


def test_restart_with_the_same_digest_makes_no_second_submit(watch, setup):
    watch.sync(setup.config(), _Backend())
    state = json.loads(setup.state.read_text())
    assert state["profile"] == "notes" and state["ingestion_id"] == "ing-1"
    backend, clock = _Backend(), _Clock(stop=300)
    with pytest.raises(KeyboardInterrupt):
        watch.watch(setup.config(), backend, TIMING, clock)
    assert backend.submits == []


def test_a_crash_during_the_copy_does_not_lock_the_mirror(watch, setup, monkeypatch):
    real, calls = os.replace, []

    def crash_on_second_copy(source, target):
        calls.append(target)
        if Path(target).name == "b.md":
            raise KeyboardInterrupt
        real(source, target)

    monkeypatch.setattr(watch.os, "replace", crash_on_second_copy)
    with pytest.raises(KeyboardInterrupt):
        watch.sync(setup.config(), _Backend())
    monkeypatch.setattr(watch.os, "replace", real)
    assert _mirror(setup) == {"a.md": "alpha"}
    assert watch.sync(setup.config(), _Backend()) == "submitted"
    assert _mirror(setup) == {"a.md": "alpha", "sub/b.md": "beta"}


@pytest.mark.parametrize("status", ["pending", "running"])
def test_busy_profile_skips_the_submit(watch, setup, capsys, status):
    """The running job is on the last page: the Backend lists oldest first."""
    backend = _Backend(pages=(
        [{"profile": "notes", "status": "succeeded"}, {"profile": "other", "status": "running"}],
        [{"profile": "notes", "status": status}],
    ))
    assert watch.sync(setup.config(), backend) == "busy"
    assert backend.submits == [] and len(backend.reads) == 2
    assert "busy" in capsys.readouterr().out
    assert watch.sync(setup.config(), _Backend()) == "submitted"


def test_busy_when_the_backend_defers_without_a_job(watch, setup):
    deferred = _Backend(answer=(202, {"ingestion_id": "ing-1", "job_id": None, "status": "pending"}, {}))
    assert watch.sync(setup.config(), deferred) == "busy"
    assert watch.sync(setup.config(), _Backend()) == "submitted"


class _Clock:
    """Runs ``edits`` at their time and interrupts the loop at ``stop``."""

    def __init__(self, stop, edits=None):
        self.now, self.stop, self.edits = 0, stop, dict(edits or {})

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        for due in [t for t in self.edits if t <= self.now]:
            self.edits.pop(due)()
        if self.now > self.stop:
            raise KeyboardInterrupt


def _write(path, text, stamp):
    def edit():
        path.write_text(text)
        os.utime(path, (stamp, stamp))
    return edit


def test_debounce_joins_partial_writes_into_one_submit(watch, setup):
    watch.sync(setup.config(), _Backend())
    note, mirrored = setup.source / "a.md", []
    backend = _Backend()
    record = backend.__call__

    def call(method, path, body=None):
        if method == "POST":
            mirrored.append(_mirror(setup)["a.md"])
        return record(method, path, body)

    clock = _Clock(stop=200, edits={20: _write(note, "part", 1), 25: _write(note, "part o", 2),
                                    30: _write(note, "part one", 3)})
    with pytest.raises(KeyboardInterrupt):
        watch.watch(setup.config(), call, TIMING, clock)
    assert mirrored == ["part one"]


def test_debounce_keeps_the_minimum_time_between_submits(watch, setup):
    times, backend = [], _Backend()
    clock = _Clock(stop=300, edits={20: _write(setup.source / "a.md", "two", 1)})

    def call(method, path, body=None):
        if method == "POST":
            times.append(clock.now)
        return backend(method, path, body)

    with pytest.raises(KeyboardInterrupt):
        watch.watch(setup.config(), call, TIMING, clock)
    assert len(times) == 2 and times[1] - times[0] >= TIMING.min_submit_interval


def test_an_unreachable_backend_is_retried(watch, setup, capsys):
    answers = [(None, {}, {}), (200, [], {}), (202, {"ingestion_id": "ing-2", "job_id": "j", "status": "pending"}, {})]
    with pytest.raises(KeyboardInterrupt):
        watch.watch(setup.config(), lambda *_a: answers.pop(0), TIMING, _Clock(stop=300))
    assert answers == [] and "the Backend is unreachable; retrying" in capsys.readouterr().err
    assert json.loads(setup.state.read_text())["ingestion_id"] == "ing-2"


@pytest.mark.parametrize("answer", [
    (401, {"detail": "service credential required"}, {}),
    (202, {"ingestion_id": "ing-1", "job_id": None, "status": "failed"}, {}),
])
def test_a_refused_or_failed_submit_is_not_recorded(watch, setup, answer):
    with pytest.raises(watch.WatchError):
        watch.sync(setup.config(), _Backend(answer=answer))
    assert json.loads(setup.state.read_text())["last_submitted_digest"] is None


def test_unsafe_folders_are_refused(watch, setup, tmp_path):
    setup.corpus.mkdir()
    (setup.corpus / "other.md").write_text("not ours")
    unsafe = [
        setup.config(),
        watch.Config(setup.source, setup.source / "mirror", "notes", setup.state),
        watch.Config(setup.source, tmp_path, "notes", setup.state),
        watch.Config(setup.source, tmp_path / "new", "notes", tmp_path / "new" / "state.json"),
        watch.Config(tmp_path / "missing", tmp_path / "new", "notes", setup.state),
    ]
    for config in unsafe:
        with pytest.raises(watch.WatchError):
            watch.sync(config, _Backend())
    assert (setup.corpus / "other.md").read_text() == "not ours"


def test_the_token_is_never_printed(watch, setup, monkeypatch, capsys):
    token = "service-token-that-must-not-leak"
    monkeypatch.setenv("ATLAS_BACKEND_TOKEN", token)
    monkeypatch.setenv("ATLAS_BACKEND_HOST_ENDPOINT", "http://localhost:1")
    sent = []

    def urlopen(request, timeout):
        sent.append(request.get_header("Authorization"))
        raise OSError(token)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    args = ["sync", "--source", str(setup.source), "--corpus-dir", str(setup.corpus),
            "--profile", "notes", "--state", str(setup.source / "my-state.json")]
    assert watch.main(args) == 2
    captured = capsys.readouterr()
    assert sent == [f"Bearer {token}"] and token not in captured.out + captured.err
    assert "my-state.json" not in _mirror(setup)
