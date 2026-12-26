"""Mirror a local folder into an Atlas RAG corpus and submit it when it changes.

Run it as described in docs/operations/reusing-atlas.md (section 6.10).
It uses only the standard library. The Backend reads every file under a corpus
path, so the filtered mirror is what keeps `.git` and secrets out of it.
"""

import argparse
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

INGESTIONS_PATH = "/api/rag/ingestions"
MAX_PAGES = 25
# Without the Celery tier the Backend answers a submit when the ingestion ends.
TIMEOUTS = {"GET": 60, "POST": 7200}
STATE_NAME = ".rag-watch-state.json"
DEFAULT_EXCLUDES = (".git/", ".env*", "*.pem", "*.key", "id_rsa*", "node_modules/", "__pycache__/",
                    "*.tmp", "*.swp", ".DS_Store", STATE_NAME + "*")


class WatchError(RuntimeError):
    """The pass cannot continue; the message is safe to print."""


@dataclass
class Config:
    source: Path
    corpus_dir: Path
    profile: str
    state: Path
    include: tuple = ()
    exclude: tuple = ()
    on_delete: str = "keep"


@dataclass
class Plan:
    added: list = field(default_factory=list)
    updated: list = field(default_factory=list)
    deleted: list = field(default_factory=list)

    def __bool__(self):
        return bool(self.added or self.updated or self.deleted)


# ─── Files ───────────────────────────────────────────────────────────


def is_excluded(relpath, exclude=()):
    """A pattern matches the whole path or any one part of it. Case is ignored."""
    path = relpath.lower()
    for pattern in (*DEFAULT_EXCLUDES, *exclude):
        pattern = pattern.lower().rstrip("/")
        if fnmatchcase(path, pattern) or any(fnmatchcase(part, pattern) for part in path.split("/")):
            return True
    return False


def _wanted(relpath, include, exclude):
    if is_excluded(relpath, exclude):
        return False
    name = relpath.rsplit("/", 1)[-1]
    return not include or any(fnmatchcase(relpath, p) or fnmatchcase(name, p) for p in include)


def list_files(root):
    """Regular files under ``root`` as relative paths. Symlinks are never followed."""
    for folder, _dirs, names in os.walk(root):
        for name in names:
            path = Path(folder, name)
            if path.is_file() and not path.is_symlink():
                yield path.relative_to(root).as_posix(), path


def snapshot(source, include, exclude):
    """Sizes and times of the wanted files: a cheap test for "still changing"."""
    seen = {}
    for relpath, path in list_files(source):
        if _wanted(relpath, include, exclude):
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            seen[relpath] = (stat.st_size, stat.st_mtime_ns)
    return seen


def scan(source, include=(), exclude=()):
    """``{relative path: sha256}`` of the wanted files."""
    found = {}
    for relpath, path in list_files(source):
        if _wanted(relpath, include, exclude):
            try:
                found[relpath] = file_digest(path)
            except FileNotFoundError:
                continue
    return found


def file_digest(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def corpus_digest(files):
    lines = sorted(f"{relpath}\0{sha}\n" for relpath, sha in files.items())
    return hashlib.sha256("".join(lines).encode()).hexdigest()


# ─── State and plan ──────────────────────────────────────────────────


def load_state(config):
    try:
        state = json.loads(config.state.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"profile": config.profile, "managed_files": {}, "last_submitted_digest": None,
                "ingestion_id": None}
    except ValueError as exc:
        raise WatchError(f"{config.state} is not valid JSON") from exc
    if state.get("profile") != config.profile:
        raise WatchError(f"{config.state} belongs to profile {state.get('profile')!r}; use another --state")
    # A file that someone removed from the mirror is copied again.
    state["managed_files"] = {relpath: sha for relpath, sha in state["managed_files"].items()
                              if (config.corpus_dir / relpath).is_file()}
    return state


def save_state(config, state):
    temporary = config.state.with_name(config.state.name + ".new")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, config.state)


def check_folders(config, state):
    source, corpus = config.source.resolve(), config.corpus_dir.resolve()
    if not source.is_dir():
        raise WatchError(f"--source {source} is not a folder")
    if source == corpus or source in corpus.parents or corpus in source.parents:
        raise WatchError("--source and --corpus-dir must not contain each other")
    if corpus in config.state.resolve().parents:
        raise WatchError("--state must be outside --corpus-dir, or the Backend ingests it")
    unmanaged = sorted(relpath for relpath, _path in list_files(corpus) if relpath not in state["managed_files"])
    if unmanaged:
        raise WatchError(f"{corpus} holds {len(unmanaged)} file(s) this watcher did not write, "
                         f"for example {unmanaged[0]!r}; use an empty folder")


def diff(mirror, scanned):
    return Plan(
        added=sorted(scanned.keys() - mirror.keys()),
        updated=sorted(p for p in scanned.keys() & mirror.keys() if scanned[p] != mirror[p]),
        deleted=sorted(mirror.keys() - scanned.keys()),
    )


def to_remove(plan, config):
    """Deleted sources that leave the mirror. A file that is excluded now always leaves."""
    return [p for p in plan.deleted if config.on_delete == "apply" or is_excluded(p, config.exclude)]


def render_plan(plan, config):
    removed = set(to_remove(plan, config))
    lines = [f"+ {p}" for p in plan.added] + [f"~ {p}" for p in plan.updated]
    for relpath in plan.deleted:
        effect = ("leaves the mirror; the next ingestion removes it from Weaviate and LightRAG" if relpath in removed
                  else "stays in the mirror and stays searchable (--on-delete keep)")
        lines.append(f"- {relpath}  [{effect}]")
    return "\n".join(lines) or "no changes"


def apply_plan(plan, config, state):
    """Bring the mirror in line with ``plan`` and record what it holds."""
    managed = state["managed_files"]
    config.corpus_dir.mkdir(parents=True, exist_ok=True)
    # Recorded before the copy, so a crash leaves no file the next run refuses.
    managed.update({relpath: "" for relpath in plan.added})
    save_state(config, state)
    # Beside the corpus and not in it: the Backend reads every file it finds there.
    with tempfile.TemporaryDirectory(prefix=".rag-watch-", dir=config.corpus_dir.parent) as scratch:
        for relpath in plan.added + plan.updated:
            temporary, target = Path(scratch, "copy"), config.corpus_dir / relpath
            try:
                shutil.copyfile(config.source / relpath, temporary, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if temporary.is_symlink():  # replaced by a link since the scan
                temporary.unlink()
                continue
            managed[relpath] = file_digest(temporary)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(temporary, target)
    for relpath in to_remove(plan, config):
        (config.corpus_dir / relpath).unlink(missing_ok=True)
        del managed[relpath]
    state["managed_files"] = {p: sha for p, sha in managed.items() if sha}
    save_state(config, state)


# ─── Backend ─────────────────────────────────────────────────────────


def http_client(base_url, token=None):
    """``call(method, path, body) -> (status | None, payload, headers)``."""

    def call(method, path, body=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(base_url.rstrip("/") + path, data, headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUTS[method]) as response:
                return response.status, _json(response.read()), dict(response.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, _json(exc.read()), dict(exc.headers)
        except OSError:
            return None, {}, {}

    return call


def _json(raw):
    try:
        return json.loads(raw or b"{}")
    except ValueError:
        return {}


def _expect(answer, accepted):
    status, payload, headers = answer
    if status in accepted:
        return payload, {key.lower(): value for key, value in headers.items()}
    if status is None:
        raise WatchError("the Backend is unreachable")
    detail = payload.get("detail") if isinstance(payload, dict) else None
    raise WatchError(f"the Backend answered HTTP {status}: {detail or 'no detail'}")


def is_busy(call, profile):
    """True while an ingestion of ``profile`` waits or runs. Pages run oldest first."""
    cursor = ""
    for _page in range(MAX_PAGES):
        query = {"limit": 200, **({"cursor": cursor} if cursor else {})}
        records, headers = _expect(call("GET", f"{INGESTIONS_PATH}?{urllib.parse.urlencode(query)}"), (200,))
        if any(r.get("profile") == profile and r.get("status") in ("pending", "running") for r in records):
            return True
        cursor = headers.get("x-atlas-next-cursor", "")
        if not cursor:
            return False
    return False


def submit(call, profile):
    """Submit the profile. Returns its ingestion id, or None when it must be sent again."""
    payload, _headers = _expect(call("POST", INGESTIONS_PATH, {"profile": profile}), (200, 202))
    status = payload.get("status")
    if status in ("failed", "cancelled"):
        raise WatchError(f"ingestion {payload.get('ingestion_id')} is {status}")
    # Without a worker job, "pending" means that another ingestion holds the collection.
    if status == "pending" and not payload.get("job_id"):
        return None
    return payload.get("ingestion_id")


# ─── Commands ────────────────────────────────────────────────────────


def sync(config, call, *, preview=False):
    """One pass. Returns ``preview``, ``unchanged``, ``busy`` or ``submitted``."""
    state = load_state(config)
    check_folders(config, state)
    plan = diff(state["managed_files"], scan(config.source, config.include, config.exclude))
    if preview:
        print(render_plan(plan, config))
        return "preview"
    if plan.added or plan.updated or to_remove(plan, config):
        print(render_plan(plan, config))
        apply_plan(plan, config, state)
    digest = corpus_digest(state["managed_files"])
    if digest == state["last_submitted_digest"] or not (state["managed_files"] or state["ingestion_id"]):
        return "unchanged"
    ingestion_id = None if is_busy(call, config.profile) else submit(call, config.profile)
    if ingestion_id is None:
        print(f"busy: another ingestion of {config.profile} is not finished; nothing submitted")
        return "busy"
    state.update(last_submitted_digest=digest, ingestion_id=ingestion_id)
    save_state(config, state)
    print(f"submitted {config.profile}: ingestion {ingestion_id}")
    return "submitted"


def watch(config, call, timing, clock=time):
    """Poll until interrupted. ``timing`` has interval, debounce and min_submit_interval."""
    seen, changed_at, settled = None, clock.monotonic(), None
    next_submit = changed_at
    while True:
        now = clock.monotonic()
        current = snapshot(config.source, config.include, config.exclude)
        if current != seen:
            seen, changed_at = current, now
        elif current != settled and now - changed_at >= timing.debounce and now >= next_submit:
            try:
                outcome = sync(config, call)
            except WatchError as exc:
                print(f"error: {exc}; retrying", file=sys.stderr)
                outcome = "error"
            if outcome in ("submitted", "unchanged"):
                settled = current
            if outcome != "unchanged":
                next_submit = now + timing.min_submit_interval
        clock.sleep(timing.interval)


def require_env(name):
    value = os.environ.get(name)
    if not value:
        raise WatchError(f"set {name}; see docs/operations/reusing-atlas.md section 6.10")
    return value


def _parser():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("plan", "preview the changes; write nothing"), ("sync", "run one pass"),
                       ("watch", "run until interrupted")):
        command = commands.add_parser(name, help=text)
        command.add_argument("--source", type=Path, required=True, help="the folder to watch")
        command.add_argument("--corpus-dir", type=Path, required=True,
                             help="this profile's folder under the Backend's corpus mount")
        command.add_argument("--profile", required=True, help="the rag_ingestion profile to submit")
        command.add_argument("--include", action="append", default=[], metavar="GLOB")
        command.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                             help="added to the built-in list, which cannot be turned off")
        command.add_argument("--on-delete", choices=("keep", "apply"), default="keep")
        command.add_argument("--state", type=Path, default=Path(STATE_NAME))
        if name == "watch":
            command.add_argument("--interval", type=float, default=5)
            command.add_argument("--debounce", type=float, default=10)
            command.add_argument("--min-submit-interval", type=float, default=60)
    return parser


def main(argv=None, call=None, clock=time):
    args = _parser().parse_args(argv)
    exclude = list(args.exclude)
    if args.source.resolve() in args.state.resolve().parents:
        exclude.append(args.state.name + "*")
    config = Config(args.source, args.corpus_dir, args.profile, args.state,
                    tuple(args.include), tuple(exclude), args.on_delete)
    try:
        if call is None and args.command != "plan":
            call = http_client(require_env("ATLAS_BACKEND_HOST_ENDPOINT"), require_env("ATLAS_BACKEND_TOKEN"))
        if args.command == "watch":
            check_folders(config, load_state(config))
            watch(config, call, args, clock)
        return 1 if sync(config, call, preview=args.command == "plan") == "busy" else 0
    except WatchError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
