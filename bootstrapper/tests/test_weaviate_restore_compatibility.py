"""Weaviate snapshots from the previous pinned release stay restorable (#1286).

New backups always record the exact pinned release. The restore gate accepts an
explicit list of releases whose native backups load into the pinned image, and
rejects every other release or a mismatched image/version pair (exercised
through restore-databases.sh in test_database_volume_backup_contracts.py).
"""
from __future__ import annotations

from pathlib import Path
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import os
import secrets
import shutil
import subprocess
import re
import sys
import tarfile
import threading
import types
import uuid

import pytest
import yaml

from tests.test_database_backup_repair_contracts import _module, _shell_function
from tests.test_database_volume_backup_contracts import (
    NEO4J_VERSION,
    WEAVIATE_VERSION,
    _resign_metadata,
    _signed_database_publication,
)

from tests.test_database_backup_live_integration import (
    PREVIOUS_WEAVIATE_IMAGE,
    WEAVIATE_IMAGE,
    OwnedDocker,
    _start_weaviate,
    _wait_weaviate_operation,
    _weaviate_json,
    exact_docker,  # noqa: F401 - pytest fixture used by the live drill
)


REPO = Path(__file__).resolve().parents[2]
SNAPSHOTS = REPO / "services/backup/init/scripts/database-snapshots.sh"
RESTORE_DATABASES = REPO / "services/backup/init/scripts/restore-databases.sh"
ORCHESTRATOR = REPO / "services/backup/database_orchestrator.py"
PINNED = WEAVIATE_IMAGE.rpartition(":")[2]
PREVIOUS = PREVIOUS_WEAVIATE_IMAGE.rpartition(":")[2]


def _shell_value(name: str) -> str:
    text = SNAPSHOTS.read_text(encoding="utf-8")
    matches = re.findall(rf'^{name}="([^"]*)"$', text, re.M)
    assert len(matches) == 1, name
    return matches[0]


def test_backup_restore_and_runtime_pin_one_weaviate_release() -> None:
    manifest = yaml.safe_load((REPO / "services/weaviate/service.yml").read_text())
    (image,) = [
        row["default"] for row in manifest["images"] if row["var"] == "WEAVIATE_IMAGE"
    ]
    assert image == WEAVIATE_IMAGE
    assert f'WEAVIATE_IMAGE = "{WEAVIATE_IMAGE}"' in ORCHESTRATOR.read_text(
        encoding="utf-8"
    )
    assert (
        _shell_value("EXPECTED_WEAVIATE_IMAGE"),
        _shell_value("EXPECTED_WEAVIATE_VERSION"),
    ) == (WEAVIATE_IMAGE, PINNED)
    assert _shell_value("RESTORABLE_WEAVIATE_VERSIONS").split() == [PREVIOUS, PINNED]


def test_previous_release_backup_restores_into_the_pinned_image(
    exact_docker: None,
) -> None:
    """A native backup the previous release took serves on the pin, vectors intact."""
    owned = OwnedDocker("weaviate-upgrade")
    network = owned.network("source-network")
    restore_network = owned.network("restore-network")
    source = owned.volume("source")
    backups = owned.volume("backups")
    restored = owned.volume("restored")
    source_name = owned.container("source")
    restored_name = owned.container("restored")
    snapshot_id = f"atlas-upgrade-{owned.token}"
    object_id = str(uuid.uuid4())
    vector = [0.1, 0.2, 0.3, 0.4]
    try:
        _start_weaviate(
            owned, source_name, network, source, backups, image=PREVIOUS_WEAVIATE_IMAGE
        )
        assert _weaviate_json(source_name, "/v1/meta")["version"] == PREVIOUS
        _weaviate_json(
            source_name, "/v1/schema",
            body={
                "class": "AtlasUpgradeDrill", "vectorizer": "none",
                "properties": [{"name": "generation", "dataType": ["text"]}],
            },
        )
        _weaviate_json(
            source_name, "/v1/objects",
            body={
                "class": "AtlasUpgradeDrill", "id": object_id, "vector": vector,
                "properties": {"generation": "previous-release"},
            },
        )
        started = _weaviate_json(
            source_name, "/v1/backups/filesystem", body={"id": snapshot_id}
        )
        _wait_weaviate_operation(
            source_name, f"/v1/backups/filesystem/{snapshot_id}", started
        )

        _start_weaviate(owned, restored_name, restore_network, restored, backups)
        restore_path = f"/v1/backups/filesystem/{snapshot_id}/restore"
        restoring = _weaviate_json(restored_name, restore_path, body={})
        _wait_weaviate_operation(restored_name, restore_path, restoring)

        assert _weaviate_json(restored_name, "/v1/meta")["version"] == PINNED
        restored_object = _weaviate_json(
            restored_name, f"/v1/objects/AtlasUpgradeDrill/{object_id}?include=vector"
        )
        assert restored_object["properties"] == {"generation": "previous-release"}
        assert restored_object["vector"] == pytest.approx(vector)
        nearest = _weaviate_json(
            restored_name, "/v1/graphql",
            body={"query": (
                "{ Get { AtlasUpgradeDrill(nearVector: {vector: [0.1, 0.2, 0.3, 0.4]}, "
                "limit: 1) { generation } } }"
            )},
        )
        assert nearest["data"]["Get"]["AtlasUpgradeDrill"] == [
            {"generation": "previous-release"}
        ]
    finally:
        owned.cleanup()

_STATUS_WGET = r"""#!/bin/sh
out=/dev/null method=GET
while [ "$#" -gt 1 ]; do
  case "$1" in -O) out=$2; shift ;; --post-data=*) method=POST ;; esac
  shift
done
printf '%s %s\n' "$method" "$1" >>"$WGET_LOG"
case "$method:$1" in
  GET:*/v1/meta) printf '{"version":"%s"}' "$WEAVIATE_VERSION" >"$out" ;;
  POST:*)
    mkdir -p "$DATABASE_WEAVIATE_SNAPSHOT_ROOT/$FIXTURE_SNAPSHOT_ID"
    printf 'owned snapshot' >"$DATABASE_WEAVIATE_SNAPSHOT_ROOT/$FIXTURE_SNAPSHOT_ID/backup.json"
    printf '{"status":"STARTED"}' >"$out"
    ;;
  *)
    if [ -e "$WGET_LOG.cancelled" ]; then printf '{"status":"CANCELED"}' >"$out"; exit 0; fi
    case "$STATUS_RESPONSE" in
      transport-success) printf '{"status":"SUCCESS"}' >"$out"; exit 4 ;;
      truncated-success) printf '{"status":"SUCCESS"' >"$out"; exit 4 ;;
      empty-error) : >"$out"; exit 4 ;;
      over-limit)
        { printf '{"status":"SUCCESS","padding":"'; head -c 65536 /dev/zero | tr '\000' x; printf '"}'; } >"$out"
        ;;
      failed) printf '{"status":"FAILED"}' >"$out" ;;
      unfinished) printf '{"status":"TRANSFERRING"}' >"$out" ;;
      *) printf '{"status":"SUCCESS"}' >"$out" ;;
    esac
    ;;
esac
"""

# The cancel uses curl (#1376); this logs it in the format of the wget calls.
_CANCEL_CURL = r"""#!/bin/sh
for last; do :; done
printf 'DELETE %s\n' "$last" >>"$WGET_LOG"
: >"$WGET_LOG.cancelled"
"""


def _weaviate_status_capture(
    tmp_path: Path, mode: str, version: str | None = None, cancel_url: str | None = None
):
    """With ``cancel_url`` the real curl cancels at that server, after no wait."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fakes = {"wget": _STATUS_WGET} if cancel_url else {"wget": _STATUS_WGET, "curl": _CANCEL_CURL}
    for name, body in fakes.items():
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()
    log = tmp_path / "wget.log"
    snapshot_id = f"atlas-20260101_000000-{'b' * 32}"
    version = version or re.search(r'^EXPECTED_WEAVIATE_VERSION="([^"]+)"', SNAPSHOTS.read_text(), re.M)[1]
    script = (
        f"set -eu\n. '{SNAPSHOTS}'\nrun_bounded() {{ \"$@\"; }}\n"
        f"capture_database_snapshots '{work}' 20260101_000000 {'b' * 32}\n"
    )
    result = subprocess.run(
        ["sh", "-c", script], text=True, capture_output=True, check=False, timeout=30,
        env={"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
             "WGET_LOG": str(log), "WEAVIATE_VERSION": version,
             "STATUS_RESPONSE": mode, "FIXTURE_SNAPSHOT_ID": snapshot_id,
             "BACKUP_MANIFEST_HMAC_KEY": "5" * 64, "BACKUP_DEPLOYMENT_ID": "atlas-test",
             "BACKUP_NEO4J_SOURCE": "disabled", "BACKUP_WEAVIATE_SOURCE": "container",
             "DATABASE_WEAVIATE_SNAPSHOT_ROOT": str(tmp_path / "weaviate"),
             "WEAVIATE_URL": cancel_url or "http://weaviate:8080",
             "BACKUP_COMMAND_TIMEOUT_SECONDS": "0" if cancel_url else "5",
             "BACKUP_DATABASE_QUIESCE_TIMEOUT_SECONDS": "5"},
    )
    return result, work, log.read_text().splitlines(), snapshot_id


@pytest.mark.parametrize("mode, error", [
    ("transport-success", None), ("truncated-success", None),
    ("over-limit", "response exceeded the 64 KiB contract"),
    ("empty-error", None), ("failed", "Weaviate backup failed"),
])
def test_weaviate_capture_rejects_invalid_status_response(tmp_path: Path, mode: str, error: str | None):
    result, work, calls, snapshot_id = _weaviate_status_capture(tmp_path, mode)
    assert result.returncode == 1, result.stdout + result.stderr
    _assert_no_database_publication(work)
    assert "captured Neo4j" not in result.stdout
    url = f"http://weaviate:8080/v1/backups/filesystem/{snapshot_id}"
    assert calls[-2:] == [f"DELETE {url}", f"GET {url}"]
    assert sum(call.startswith("DELETE ") for call in calls) == 1
    assert "did not settle" not in result.stderr
    if error is None:
        # A wget transport failure fails the capture before any body diagnostic.
        assert "backup: Weaviate" not in result.stderr, result.stderr
    else:
        assert error in result.stderr


def _assert_no_database_publication(work: Path):
    assert not (work / "databases.manifest").exists()
    assert not (work / "databases.complete").exists()
    assert not (work / "weaviate.snapshot.tar.gz").exists()


def test_weaviate_capture_preserves_successful_status_response(tmp_path: Path):
    result, work, calls, snapshot_id = _weaviate_status_capture(tmp_path, "success")
    assert result.returncode == 0, result.stderr
    assert (work / "databases.complete").exists()
    assert "weaviate_state=complete\n" in (work / "databases.manifest").read_text()
    assert (work / "weaviate.snapshot.tar.gz").exists()
    assert "captured Neo4j (offline) and Weaviate (online) snapshots" in result.stdout
    assert calls == ["GET http://weaviate:8080/v1/meta",
                     "POST http://weaviate:8080/v1/backups/filesystem",
                     f"GET http://weaviate:8080/v1/backups/filesystem/{snapshot_id}"]


@pytest.mark.parametrize(("status", "settles"), [(204, True), (422, False), (500, False)])
def test_weaviate_cancel_over_http_never_hides_the_timeout(tmp_path: Path, status: int, settles: bool):
    """The real curl cancels a mock Weaviate. A refused cancel only adds a
    warning after the timeout error (#1376)."""
    requests: list[tuple[str, str | None]] = []

    class MockWeaviate(BaseHTTPRequestHandler):
        def do_DELETE(self) -> None:
            requests.append((self.path, self.headers.get("Authorization")))
            if settles:
                (tmp_path / "wget.log.cancelled").touch()
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args: object) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), MockWeaviate) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        result, _work, _calls, snapshot_id = _weaviate_status_capture(
            tmp_path, "unfinished", cancel_url=f"http://127.0.0.1:{server.server_port}"
        )
        server.shutdown()

    # Weaviate allows anonymous access on the stack network, so no credential is sent.
    assert requests == [(f"/v1/backups/filesystem/{snapshot_id}", None)]
    assert result.returncode == 1
    assert result.stderr.splitlines()[0] == "backup: Weaviate backup timed out"
    assert ("cancellation did not settle" in result.stderr) is not settles


def test_staged_restore_timeout_keeps_its_error_and_removes_the_container(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The staged image has no DELETE client. Its failed cancel request replaced
    the timeout error; removing the container is what stops the restore (#1376)."""
    module = _module()
    coordinator = module.DatabaseCoordinator(tmp_path, token="a" * 32, timeout=5)
    monkeypatch.setattr(module.DatabaseCoordinator, "data_timeout", 0)
    coordinator._start_owned = lambda *_args: "staged-weaviate"
    coordinator._wait_exec = lambda *_args, **_kwargs: ""
    events: list[str] = []

    def run(command, **_kwargs):
        method = "DELETE" if "--method=DELETE" in command else "POST"
        events.append(method)
        return subprocess.CompletedProcess(
            command, int(method == "DELETE"), '{"status":"STARTED"}', ""
        )

    coordinator.runner = types.SimpleNamespace(
        create_volume=lambda _role: "stage-volume", run=run, remove_container=events.append
    )
    with pytest.raises(module.ContractError, match="restore timed out"):
        coordinator.validate_weaviate_stage("artifacts", "stage", "snapshot")
    assert events == ["POST", "staged-weaviate"]


@pytest.mark.parametrize("method", ["POST", "GET"])
def test_weaviate_request_preserves_transport_error_in_condition(tmp_path: Path, method: str):
    response = tmp_path / "response"
    harness = (
        "set -eu\nrun_bounded() { if [ \"$1\" = wget ]; then "
        "printf '{\"status\":\"SUCCESS\"}' >\"$4\"; return 4; fi; \"$@\"; }\n"
        + _shell_function(SNAPSHOTS, "weaviate_request")
        + f"if weaviate_request {method} http://weaviate.test/status '{response}' '{{}}'; then exit 0; else exit $?; fi\n"
    )
    result = subprocess.run(["sh", "-c", harness], text=True, capture_output=True, check=False, timeout=5)
    assert result.returncode == 4, result.stderr
    assert response.read_text() == '{"status":"SUCCESS"}'


def test_weaviate_capture_refuses_an_unpinned_server_before_any_backup(tmp_path: Path):
    """The previous release stays restorable, but a new capture needs the exact pin."""
    result, work, calls, _snapshot_id = _weaviate_status_capture(tmp_path, "success", PREVIOUS)
    assert result.returncode == 78, result.stderr
    assert f"got Weaviate {PREVIOUS}" in result.stderr
    _assert_no_database_publication(work)
    assert calls == ["GET http://weaviate:8080/v1/meta"]


@pytest.mark.parametrize("pair", [
    (WEAVIATE_IMAGE, PINNED, 0), (PREVIOUS_WEAVIATE_IMAGE, PREVIOUS, 0),
    (PREVIOUS_WEAVIATE_IMAGE, PINNED, 1), (WEAVIATE_IMAGE, PREVIOUS, 1),
    ("cr.weaviate.io/semitechnologies/weaviate:1.38.12", PINNED, 1),
])
def test_signed_snapshot_gate_needs_an_agreeing_restorable_weaviate_pair(pair):
    """restore-databases.sh admits a signed set through this predicate (#1286)."""
    image, version, status = pair
    result = subprocess.run(
        ["sh", "-c", '. "$1"; weaviate_snapshot_is_restorable "$2" "$3"', "sh", str(SNAPSHOTS), image, version],
        text=True, capture_output=True, check=False, timeout=10,
    )
    assert result.returncode == status, result.stderr


# --- restore-databases.sh refuses unsafe requests before any S3 access -------
def _restore_prepare(tmp_path: Path, overrides: dict[str, str], mode: str = "prepare"):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    mc = bin_dir / "mc"
    mc.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >>"{tmp_path / "mc.log"}"\nexit 22\n', encoding="utf-8")
    mc.chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin", "BACKUP_TIMESTAMP": "20260830_010203",
        "BACKUP_MANIFEST_HMAC_KEY": "6" * 64, "BACKUP_DEPLOYMENT_ID": "atlas-test",
        "BACKUP_S3_MODE": "external", "BACKUP_S3_ENDPOINT": "https://s3.example.test",
        "BACKUP_S3_ACCESS_KEY": "access", "BACKUP_S3_SECRET_KEY": "secret", **overrides,
    }
    return subprocess.run(
        ["sh", str(RESTORE_DATABASES), mode], env=env,
        text=True, capture_output=True, check=False, timeout=30,
    )


@pytest.mark.parametrize("case", [
    ({"BACKUP_RESTORE_TOKEN": "../x"}, "prepare", "invalid ownership token"),
    ({"BACKUP_RESTORE_TOKEN": "e" * 31}, "prepare", "invalid ownership token"),
    ({"BACKUP_RESTORE_TOKEN": "e" * 33}, "prepare", "invalid ownership token"),
    ({"BACKUP_RESTORE_TOKEN": "E" * 32}, "prepare", "invalid ownership token"),
    ({}, "apply", "only prepare mode is supported"),
    ({"BACKUP_NEO4J_SOURCE": "localhost"}, "prepare", "localhost source is unsupported"),
    ({"BACKUP_NEO4J_SOURCE": "external"}, "prepare", "invalid Neo4j source"),
    ({"BACKUP_WEAVIATE_SOURCE": "CONTAINER"}, "prepare", "invalid Weaviate source"),
], ids=["path-token", "short-token", "long-token", "uppercase-token", "apply-mode",
        "localhost-source", "neo4j-source", "weaviate-source"])
def test_restore_prepare_rejects_unsafe_requests_before_s3(tmp_path: Path, case):
    overrides, mode, message = case
    result = _restore_prepare(tmp_path, {"BACKUP_RESTORE_TOKEN": "e" * 32, **overrides}, mode)
    assert result.returncode == 64, result.stderr
    assert message in result.stderr
    assert not (tmp_path / "mc.log").exists()


def test_restore_prepare_refuses_a_symlinked_restore_root(tmp_path: Path):
    token = secrets.token_hex(16)
    root = Path(f"/tmp/atlas-database-restore-test-{token}")
    target = tmp_path / "target"
    target.mkdir()
    root.symlink_to(target)
    try:
        result = _restore_prepare(tmp_path, {"BACKUP_RESTORE_TOKEN": token, "DATABASE_RESTORE_ROOT": str(root)})
        assert result.returncode == 64, result.stderr
        assert "restore root must not be a symlink" in result.stderr
        assert not list(target.iterdir())
        assert not (tmp_path / "mc.log").exists()
    finally:
        root.unlink()


def test_restore_prepare_refuses_an_existing_private_stage(tmp_path: Path):
    token = secrets.token_hex(16)
    root = Path(f"/tmp/atlas-database-restore-test-{token}")
    stage = root / f"restore-{token}"
    stage.mkdir(parents=True)
    (stage / "keep").write_text("earlier stage\n", encoding="utf-8")
    try:
        result = _restore_prepare(tmp_path, {"BACKUP_RESTORE_TOKEN": token, "DATABASE_RESTORE_ROOT": str(root)})
        assert result.returncode == 73, result.stderr
        assert "private restore stage already exists" in result.stderr
        assert (stage / "keep").read_text(encoding="utf-8") == "earlier stage\n"
        assert not Path(f"/tmp/atlas-database-restore-{token}").exists()
        assert not (tmp_path / "mc.log").exists()
    finally:
        shutil.rmtree(root)


# --- restore-databases.sh refuses unsafe archive members before extraction ---
_LINK_REFUSED = "unsafe archive link type or target"


def _add_member(archive: tarfile.TarFile, name: str, kind: bytes = tarfile.REGTYPE, linkname: str = ""):
    info = tarfile.TarInfo(name)
    info.type, info.linkname = kind, linkname
    data = b"payload" if kind == tarfile.REGTYPE else b""
    info.size = len(data)
    archive.addfile(info, io.BytesIO(data))


def _member_archive(path: Path, case: str) -> Path:
    with tarfile.open(path, "w:gz") as archive:
        if case in {"safe", "hardlink"}:
            _add_member(archive, "dir", tarfile.DIRTYPE)
            _add_member(archive, "dir/file")
        if case == "hardlink":
            _add_member(archive, "dir/hard", tarfile.LNKTYPE, "dir/file")
        elif case == "symlink":
            _add_member(archive, "dir/link", tarfile.SYMTYPE, "/etc/passwd")
        elif case in {"../escape", "/abs/escape"}:
            _add_member(archive, case)
    return path


@pytest.mark.parametrize("case", [
    ("symlink", 65, _LINK_REFUSED), ("hardlink", 65, _LINK_REFUSED),
    ("../escape", 65, "unsafe archive path"), ("/abs/escape", 65, "unsafe archive path"),
    ("empty", 65, "empty archive"), ("safe", 0, None),
], ids=["symlink", "hardlink", "parent-escape", "absolute", "empty", "safe"])
def test_safe_archive_refuses_links_escapes_and_empty_archives(tmp_path: Path, case):
    """A signed archive is still checked member by member before extraction."""
    name, status, message = case
    archive = _member_archive(tmp_path / "snapshot.tar.gz", name)
    script = (
        'run_bounded() { "$@"; }\n' + _shell_function(RESTORE_DATABASES, "safe_archive")
        + 'safe_archive "$1" "$2"\n'
    )
    result = subprocess.run(
        ["sh", "-c", script, "sh", str(archive), str(tmp_path / "listing")],
        text=True, capture_output=True, check=False, timeout=10,
    )
    assert result.returncode == status, result.stderr
    if message:
        assert message in result.stderr
    else:
        assert result.stderr == ""


def _rebind_metadata(path: Path, fields: dict[str, str], key: bytes) -> None:
    text = path.read_text(encoding="utf-8")
    for field, value in fields.items():
        text, count = re.subn(rf"^{field}=.*$", f"{field}={value}", text, flags=re.M)
        assert count == 1, field
    path.write_text(text, encoding="utf-8")
    _resign_metadata(path, key)


def _publish_symlinked_weaviate_snapshot(s3_root: Path, timestamp: str, key_hex: str) -> None:
    """A correctly signed publication whose Weaviate archive carries a symlink."""
    weaviate_id = _signed_database_publication(
        s3_root, timestamp, key_hex, (NEO4J_VERSION, WEAVIATE_VERSION)
    )
    key = bytes.fromhex(key_hex)
    complete = s3_root / "atlas-backups" / timestamp / "databases.complete"
    manifest = complete.parent / ("b" * 32) / "databases.manifest"
    archive = manifest.parent / "weaviate.snapshot.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(s3_root / "fixture" / weaviate_id, arcname=weaviate_id)
        _add_member(tar, f"{weaviate_id}/escape", tarfile.SYMTYPE, "/etc/passwd")
    _rebind_metadata(manifest, {
        "weaviate_archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "weaviate_archive_bytes": str(archive.stat().st_size),
    }, key)
    _rebind_metadata(complete, {
        "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "manifest_bytes": str(manifest.stat().st_size),
    }, key)


def _signed_restore_fake_bin(tmp_path: Path) -> Path:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "timeout").write_text('#!/bin/sh\nshift 5\nexec "$@"\n', encoding="utf-8")
    (fake_bin / "mc").write_text(
        "#!/bin/sh\n"
        "case \"$1 $2\" in 'alias import') exit 0;; esac\n"
        "[ \"$1\" = cat ] || exit 22\n"
        "path=${2#s3/}\ncat \"$S3_FIXTURE_ROOT/$path\"\n",
        encoding="utf-8",
    )
    (fake_bin / "setsid").write_text(
        f"#!{sys.executable}\nimport os, sys\nos.setsid()\nos.execvp(sys.argv[1], sys.argv[1:])\n",
        encoding="utf-8",
    )
    for executable in fake_bin.iterdir():
        executable.chmod(0o755)
    return fake_bin


def test_restore_refuses_a_signed_weaviate_archive_with_a_symlink(tmp_path: Path):
    """Pins the safe_archive call: the HMAC authenticates content, not member types."""
    timestamp, key_hex = "20260830_010203", "6" * 64
    s3_root = tmp_path / "s3"
    _publish_symlinked_weaviate_snapshot(s3_root, timestamp, key_hex)
    fake_bin = _signed_restore_fake_bin(tmp_path)
    token = secrets.token_hex(16)
    restore_root = Path(f"/tmp/atlas-database-restore-test-{token}")
    restore_root.mkdir(mode=0o700)
    (restore_root / ".restore-owner").write_text(token, encoding="utf-8")
    env = {
        **os.environ, "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        "S3_FIXTURE_ROOT": str(s3_root), "BACKUP_TIMESTAMP": timestamp,
        "BACKUP_MANIFEST_HMAC_KEY": key_hex, "BACKUP_DEPLOYMENT_ID": "atlas-test",
        "BACKUP_BUCKET": "atlas-backups", "BACKUP_S3_MODE": "external",
        "BACKUP_S3_ENDPOINT": "https://s3.example.test", "BACKUP_S3_ACCESS_KEY": "access",
        "BACKUP_S3_SECRET_KEY": "secret", "BACKUP_COMMAND_TIMEOUT_SECONDS": "5",
        "BACKUP_DATABASE_QUIESCE_TIMEOUT_SECONDS": "5",
        "BACKUP_MAX_DATABASE_ARCHIVE_BYTES": "1048576",
        "BACKUP_RESTORE_TOKEN": token, "DATABASE_RESTORE_ROOT": str(restore_root),
    }
    try:
        result = subprocess.run(
            ["sh", str(RESTORE_DATABASES), "prepare"], env=env,
            text=True, capture_output=True, check=False, timeout=30,
        )
        assert result.returncode == 65, result.stderr
        assert _LINK_REFUSED in result.stderr
        assert not (restore_root / f"restore-{token}").exists()
        assert not any(path.is_symlink() for path in restore_root.rglob("*"))
        assert not Path(f"/tmp/atlas-database-restore-{token}").exists()
    finally:
        shutil.rmtree(restore_root)
