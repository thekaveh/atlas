"""Turn a recording into timestamp-linked notes with local models.

Run it as described in README.md. It uses only the standard library and calls
two services: a speech-to-text server and a LiteLLM gateway. Everything it
writes stays in --workdir, and ``cleanup`` reports what it removed.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import urllib.error
import urllib.request
import uuid

KINDS = ("transcript", "inference")
OWN_FILES = ("audio.*", "transcript.json", "notes.md", "embeddings.*")
PROMPT = """You write notes from a meeting transcript. Each line starts with its time in seconds in brackets.

Return only a JSON list. Each item is one short note:
{"text": "<one sentence>", "kind": "transcript" or "inference", "start": <time of the line it comes from>}

- Write a note for each decision, action (with the person and the date), number and open question.
- Use kind "transcript" when a line says it directly. Use "inference" when you conclude it.
- Copy "start" exactly from the line. Do not add facts that are not in the transcript.

Transcript:
"""


class NotesError(RuntimeError):
    """The step failed; the message is safe to print."""


def require_env(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise NotesError(f"set {name}; see examples/meeting-notes/README.md")
    return value


def post(service, path, body, content_type="application/json"):
    """POST to ``$<service>_BASE_URL + path`` and return the JSON answer."""
    base_name = f"{service}_BASE_URL"
    headers = {"Content-Type": content_type}
    if key := os.environ.get(f"{service}_API_KEY", "").strip():
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(require_env(base_name).rstrip("/") + path, body, headers)
    try:
        with urllib.request.urlopen(request, timeout=1800) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise NotesError(f"{base_name} answered HTTP {exc.code} on {path}") from exc
    except ValueError as exc:
        raise NotesError(f"{base_name} did not answer with JSON on {path}") from exc
    except OSError as exc:
        raise NotesError(f"{base_name} is unreachable") from exc


# ─── Steps ───────────────────────────────────────────────────────────


def multipart(fields, audio):
    """A form body with ``fields`` and the audio file; returns (body, content type)."""
    boundary = uuid.uuid4().hex
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
             for name, value in fields.items()]
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{audio.name}"\r\n'
                 "Content-Type: application/octet-stream\r\n\r\n".encode() + audio.read_bytes() + b"\r\n")
    return b"".join(parts) + f"--{boundary}--\r\n".encode(), f"multipart/form-data; boundary={boundary}"


def transcribe(workdir, audio):
    workdir.mkdir(parents=True, exist_ok=True)
    copy = workdir / f"audio{audio.suffix.lower()}"
    shutil.copyfile(audio, copy)
    fields = {"model": os.environ.get("STT_MODEL") or "whisper-1", "response_format": "verbose_json"}
    body, content_type = multipart(fields, copy)
    answer = post("STT", "/audio/transcriptions", body, content_type)
    segments = [{"start": round(float(s["start"]), 2), "end": round(float(s["end"]), 2), "text": s["text"].strip()}
                for s in answer.get("segments") or []]
    if not segments:
        raise NotesError("timestamps unavailable: the speech server returned no segments")
    (workdir / "transcript.json").write_text(json.dumps(segments, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"transcribed {len(segments)} segments")


def parse_notes(answer):
    """The JSON list in a model's answer, which can stand in a code fence."""
    text = answer[answer.find("["): answer.rfind("]") + 1]
    try:
        notes = json.loads(text)
    except ValueError as exc:
        raise NotesError("the model did not return a JSON list of notes") from exc
    return [note for note in notes if isinstance(note, dict)]


def start_of(note):
    try:
        return round(float(note.get("start")), 2)
    except (TypeError, ValueError):
        return None


def timestamp(seconds):
    whole = int(seconds)
    return f"{whole // 3600:02d}:{whole // 60 % 60:02d}:{whole % 60:02d}"


def checked_lines(notes, starts):
    """One line per note that starts where a transcript line starts; the rest are printed."""
    kept = []
    for note in notes:
        text, start = " ".join(str(note.get("text") or "").split()), start_of(note)
        if not text or start not in starts:
            print(f"DROPPED {text!r}: no transcript line starts at {note.get('start')!r}")
            continue
        kind = note.get("kind") if note.get("kind") in KINDS else "inference"
        kept.append((start, f"- [{timestamp(start)}] {text} ({kind})"))
    return [line for _start, line in sorted(kept)]


def summarize(workdir):
    try:
        segments = json.loads((workdir / "transcript.json").read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise NotesError("no transcript.json in the workdir; run transcribe first") from exc
    transcript = "\n".join(f"[{s['start']:.2f}] {s['text']}" for s in segments)
    body = {"model": require_env("SUMMARY_MODEL"), "temperature": 0,
            "messages": [{"role": "user", "content": PROMPT + transcript}]}
    answer = post("LITELLM", "/chat/completions", json.dumps(body).encode())
    lines = checked_lines(parse_notes(answer["choices"][0]["message"]["content"] or ""),
                          {s["start"] for s in segments})
    if not lines:
        raise NotesError("no note matches the transcript; nothing written")
    (workdir / "notes.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote {len(lines)} notes")


def cleanup(workdir):
    """Remove this recipe's files and report every file in the workdir."""
    own = {path for pattern in OWN_FILES for path in workdir.glob(pattern)}
    for path in sorted(p for p in workdir.rglob("*") if p.is_file() or p.is_symlink()):
        if path in own:
            path.unlink()
        print(f"{'REMOVED' if path in own else 'KEPT'} {path}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("transcribe", "write transcript.json from a recording"),
                       ("summarize", "write notes.md from transcript.json"),
                       ("cleanup", "remove the recording, the transcript and the notes")):
        command = commands.add_parser(name, help=text)
        command.add_argument("--workdir", type=Path, required=True)
        if name == "transcribe":
            command.add_argument("--audio", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "transcribe":
            transcribe(args.workdir, args.audio)
        else:
            {"summarize": summarize, "cleanup": cleanup}[args.command](args.workdir)
    except (NotesError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
