"""Contracts for the local meeting-notes recipe (#1221), with fake HTTP."""

from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
import urllib.error
import urllib.request

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "examples/meeting-notes/notes.py"
SEGMENTS = [
    {"id": 0, "start": 0.0, "end": 4.119999, "text": " Good morning."},
    {"id": 1, "start": 4.119999, "end": 9.5, "text": " Please book the boat today."},
]
NOTES = [
    {"text": "Book the boat today.", "kind": "transcript", "start": 4.12},
    {"text": "The boat costs a lot.", "kind": "transcript", "start": 77.0},
    {"text": "The call is\n friendly.", "kind": "opinion", "start": 0},
    {"text": "No time.", "kind": "transcript"},
]


class _Response(io.BytesIO):
    def __init__(self, payload):
        super().__init__(json.dumps(payload).encode())


@pytest.fixture
def recipe(monkeypatch):
    spec = importlib.util.spec_from_file_location("meeting_notes_example", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name, value in {"STT_BASE_URL": "http://stt/v1", "STT_API_KEY": "stt-secret", "SUMMARY_MODEL": "local-model",
                        "LITELLM_BASE_URL": "http://llm/v1/", "LITELLM_API_KEY": "llm-secret"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("STT_MODEL", raising=False)
    module.requests = []
    module.answers = {
        "http://stt/v1/audio/transcriptions": {"text": "…", "segments": SEGMENTS},
        "http://llm/v1/chat/completions": {
            "choices": [{"message": {"content": "```json\n" + json.dumps(NOTES) + "\n```"}}]},
    }

    def urlopen(request, timeout):
        module.requests.append(request)
        answer = module.answers[request.full_url]
        if isinstance(answer, Exception):
            raise answer
        return _Response(answer)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return module


@pytest.fixture
def audio(tmp_path):
    path = tmp_path / "Meeting.WAV"
    path.write_bytes(b"RIFF\x00\xff audio")
    return path


def _run(recipe, workdir, command, *args):
    return recipe.main([command, "--workdir", str(workdir), *args])


def test_segments_reach_the_transcript(recipe, tmp_path, audio):
    workdir = tmp_path / "work"
    assert _run(recipe, workdir, "transcribe", "--audio", str(audio)) == 0
    assert json.loads((workdir / "transcript.json").read_text()) == [
        {"start": 0.0, "end": 4.12, "text": "Good morning."},
        {"start": 4.12, "end": 9.5, "text": "Please book the boat today."},
    ]
    (request,) = recipe.requests
    assert request.get_header("Authorization") == "Bearer stt-secret"
    for part in (b'name="model"\r\n\r\nwhisper-1\r\n', b'name="response_format"\r\n\r\nverbose_json\r\n',
                 b'name="file"; filename="audio.wav"', audio.read_bytes()):
        assert part in request.data


def test_a_server_without_segments_is_an_error(recipe, tmp_path, audio, capsys):
    recipe.answers["http://stt/v1/audio/transcriptions"] = {"text": "Good morning."}
    assert _run(recipe, tmp_path / "work", "transcribe", "--audio", str(audio)) == 1
    assert "timestamps unavailable" in capsys.readouterr().err
    assert not (tmp_path / "work" / "transcript.json").exists()


def test_a_note_without_a_transcript_line_is_dropped(recipe, tmp_path, audio, capsys):
    workdir = tmp_path / "work"
    _run(recipe, workdir, "transcribe", "--audio", str(audio))
    assert _run(recipe, workdir, "summarize") == 0
    assert (workdir / "notes.md").read_text() == (
        "- [00:00:00] The call is friendly. (inference)\n- [00:00:04] Book the boat today. (transcript)\n")
    out = capsys.readouterr().out
    assert "DROPPED 'The boat costs a lot.'" in out and "DROPPED 'No time.'" in out
    sent = json.loads(recipe.requests[-1].data)
    assert sent["model"] == "local-model"
    assert "[4.12] Please book the boat today." in sent["messages"][0]["content"]


def test_only_dropped_notes_is_an_error(recipe, tmp_path, audio, capsys):
    workdir = tmp_path / "work"
    _run(recipe, workdir, "transcribe", "--audio", str(audio))
    for content in ("I cannot do that.", json.dumps(NOTES[1:2])):
        recipe.answers["http://llm/v1/chat/completions"] = {"choices": [{"message": {"content": content}}]}
        assert _run(recipe, workdir, "summarize") == 1
        assert not (workdir / "notes.md").exists()
    capsys.readouterr()


def test_cleanup_removes_its_four_kinds_and_reports_every_file(recipe, tmp_path, capsys):
    own = ["audio.m4a", "transcript.json", "notes.md", "embeddings.npy"]
    kept = ["agenda.txt", "old/notes.md"]
    for name in own + kept:
        path = tmp_path / "work" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
    assert _run(recipe, tmp_path / "work", "cleanup") == 0
    lines = set(capsys.readouterr().out.splitlines())
    assert lines == {f"REMOVED {tmp_path / 'work' / n}" for n in own} | {f"KEPT {tmp_path / 'work' / n}" for n in kept}
    assert sorted(p.name for p in (tmp_path / "work").rglob("*") if p.is_file()) == ["agenda.txt", "notes.md"]


def test_errors_name_the_service_and_no_key(recipe, tmp_path, audio, capsys):
    url = "http://stt/v1/audio/transcriptions"
    for failure in (urllib.error.HTTPError(url, 401, "stt-secret", {}, io.BytesIO(b"stt-secret")),
                    urllib.error.URLError("stt-secret")):
        recipe.answers[url] = failure
        assert _run(recipe, tmp_path / "work", "transcribe", "--audio", str(audio)) == 1
        err = capsys.readouterr().err
        assert "STT_BASE_URL" in err and "stt-secret" not in err


def test_a_missing_model_is_named(recipe, tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("SUMMARY_MODEL")
    (tmp_path / "transcript.json").write_text("[]")
    assert _run(recipe, tmp_path, "summarize") == 1
    assert "set SUMMARY_MODEL" in capsys.readouterr().err


def test_the_recipe_never_writes_to_memory():
    assert "/memory" not in SOURCE.read_text(encoding="utf-8")
