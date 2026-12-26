"""Per-service databases go through a backup and a restore together (#1363).

The live tests run the shipped scripts against a disposable PostgreSQL. They
create the databases with the shipped ``ensure_database`` function, so owners
and grants are the ones of a real install.
"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import hmac
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import uuid

import pytest
import yaml

from tests.test_database_backup_admission import host_backup_cli  # noqa: F401 - a fixture
from tests.test_neo4j_restore_compatibility import _neo4j_snapshot
from tests.test_postgres_restore_safety import (  # noqa: F401 - disposable_postgres is a fixture
    BACKUP,
    DEPLOYMENT_ID,
    MANIFEST_HMAC_KEY,
    REPO,
    DisposablePostgres,
    _dump_database,
    _run,
    _run_restore,
    _write_backup_host_wrappers,
    _write_restore_sidecar,
    disposable_postgres,
)


SCRIPTS = REPO / "services/backup/init/scripts"
ROLE_SCRIPT = REPO / "services/supabase/db/scripts/05-scoped-roles.sh"
TIMESTAMP = "20260829_000000"
PRIMARY = "atlas_main"
# A configured name that needs quoting in SQL and in psql variables.
LITELLM = "lite llm's"
OWNERS = {LITELLM: "litellm_role", "airflow": "airflow_role", "trueforge": "trueforge_role"}
NAMES = {"LITELLM_DB_NAME": LITELLM}
ROLE_PASSWORD = "scoped-role-test"


# --- one list of databases ---------------------------------------------------


def _created_databases(role_script: str, env: dict[str, str]) -> list[str]:
    """The names that every ``ensure_database <name> <owner>`` call resolves to."""
    arguments = re.findall(r'^ensure_database "?([^"\s]+)"? "\$\w+"$', role_script, re.M)
    assert len(arguments) == len(re.findall(r"^ensure_database ", role_script, re.M))
    return [env[argument[1:]] if argument.startswith("$") else argument for argument in arguments]


def _backed_up_databases(env: dict[str, str]) -> list[str]:
    listing = subprocess.run(
        ["sh", "-c", f'. "{SCRIPTS}/service-databases.sh"\n'
         'for key in $SERVICE_DATABASES; do service_database_name "$key" || exit 1; echo; done'],
        env={"PATH": os.environ["PATH"], **env}, text=True, capture_output=True, check=False, timeout=10,
    )
    assert listing.returncode == 0, listing.stderr
    return listing.stdout.splitlines()


def _configurable_names(role_script: str) -> dict[str, str]:
    variables = re.findall(r'^ensure_database "\$(\w+)"', role_script, re.M)
    return {variable: f"custom {variable.lower()}" for variable in variables}


def test_the_backup_covers_every_database_that_db_init_creates():
    role_script = ROLE_SCRIPT.read_text(encoding="utf-8")
    names = _configurable_names(role_script)
    created = _created_databases(role_script, names)
    assert len(created) >= 8
    assert _backed_up_databases(names) == created
    # A new database that the backup does not know makes the lists differ.
    grown = role_script + 'ensure_database newservice "$NEWSERVICE_DB_USER"\n'
    assert _backed_up_databases(names) != _created_databases(grown, names)


def test_the_runner_receives_every_configurable_database_name():
    def environment(service: str, container: str) -> dict[str, str]:
        compose = yaml.safe_load((REPO / f"services/{service}/compose.yml").read_text(encoding="utf-8"))
        return compose["services"][container]["environment"]

    db_init = environment("supabase", "supabase-db-init")
    backup = environment("backup", "backup")
    names = _configurable_names(ROLE_SCRIPT.read_text(encoding="utf-8"))
    assert names
    assert {name: backup.get(name) for name in names} == {name: db_init[name] for name in names}


@pytest.mark.parametrize("name", ["host=elsewhere dbname=x", "postgresql://elsewhere/x"])
def test_a_connection_string_is_not_a_database_name(name):
    result = subprocess.run(
        ["sh", "-c", f'. "{SCRIPTS}/service-databases.sh"; service_database_name litellm'],
        env={"PATH": os.environ["PATH"], "LITELLM_DB_NAME": name},
        text=True, capture_output=True, check=False, timeout=10,
    )
    assert (result.returncode, result.stdout) == (64, "")
    assert "literal database name" in result.stderr


def test_the_host_command_shows_which_databases_were_skipped(host_backup_cli):  # noqa: F811
    state = host_backup_cli
    state.monkeypatch.setenv("BACKUP_SOURCE", "container")
    run = state.module.CommandRunner.run
    skipped = "backup: skipping mlflow: this install has no database mlflow"

    def reported(runner, command, **kwargs):
        result = run(runner, command, **kwargs)
        if command[-1] == "/scripts/backup-all.sh":
            return subprocess.CompletedProcess(command, 0, f"{skipped}\n", " Container x Creating\n")
        return result

    state.monkeypatch.setattr(state.module.CommandRunner, "run", reported)
    with pytest.raises(SystemExit) as raised:
        state.module._cli()
    assert raised.value.code == 0
    printed = state.capsys.readouterr().out
    assert skipped in printed.splitlines() and "Creating" not in printed


# --- live round trip ---------------------------------------------------------


@dataclass(frozen=True)
class Stack:
    postgres: DisposablePostgres

    def sql(self, database: str, statement: str, *, role: str | None = None) -> str:
        login = ["-U", role or "postgres"]
        result = _run(
            "docker", "exec", "-e", f"PGPASSWORD={ROLE_PASSWORD}", self.postgres.container,
            "psql", "-X", "-v", "ON_ERROR_STOP=1", *(["-h", "supabase-db"] if role else []),
            *login, "-d", database, "-Atqc", statement, check=False,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    def refuses(self, database: str, role: str) -> bool:
        with pytest.raises(AssertionError, match="permission denied for database"):
            self.sql(database, "SELECT 1", role=role)
        return True

    def databases(self, pattern: str) -> list[str]:
        query = f"SELECT datname FROM pg_database WHERE datname LIKE '{pattern}' ORDER BY datname"
        return self.sql("template1", query).splitlines()

    def drop_all(self) -> None:
        # An interrupted cutover leaves its paused session on template1, and
        # CREATE DATABASE refuses a template that is in use.
        self.sql("postgres", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'template1'")
        for name in self.databases("%"):
            if name not in {"postgres", "template0", "template1"}:
                self.postgres.drop_database(name)

    def create(self, generation: str) -> None:
        """The primary and three per-service databases, as db-init leaves them."""
        self.drop_all()
        self.postgres.create_database(PRIMARY)
        self.sql(PRIMARY, "CREATE TABLE state(value text)")
        self.sql(PRIMARY, f"INSERT INTO state VALUES ('{generation}')")
        for database, owner in OWNERS.items():
            self._ensure_database(database, owner)
        self.sql(LITELLM, _LITELLM_SCHEMA, role=OWNERS[LITELLM])
        self.sql("airflow", _AIRFLOW_SCHEMA, role=OWNERS["airflow"])

    def _ensure_database(self, database: str, owner: str) -> None:
        source = ROLE_SCRIPT.read_text(encoding="utf-8")
        functions = "".join(
            re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", source, re.M | re.S).group(0)
            for name in ("psql_admin", "ensure_database")
        )
        role = (
            f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{owner}') "
            f"THEN CREATE ROLE {owner} LOGIN PASSWORD '{ROLE_PASSWORD}'; END IF; END $$"
        )
        self.sql("template1", role)
        result = _run(
            "docker", "exec", "-e", "PGUSER=postgres", "-e", "PGHOST=/var/run/postgresql",
            "-e", "PGDATABASE=postgres", self.postgres.container, "sh", "-euc",
            functions + 'ensure_database "$1" "$2"', "sh", database, owner, check=False,
        )
        assert result.returncode == 0, result.stderr


# The key columns of LiteLLM's Prisma table and of Airflow's metadata table.
_LITELLM_SCHEMA = """
CREATE TABLE "LiteLLM_VerificationToken"(token text PRIMARY KEY, key_alias text, spend double precision);
CREATE INDEX key_alias_idx ON "LiteLLM_VerificationToken"(key_alias);
"""
_AIRFLOW_SCHEMA = """
CREATE TABLE connection(id serial PRIMARY KEY, conn_id varchar(250) UNIQUE NOT NULL, conn_type varchar(500), password varchar(5000));
CREATE TABLE dag_run(id integer);
ALTER TABLE dag_run ADD CONSTRAINT dag_run_positive CHECK (id > 0) NOT VALID;
"""
_KEY_ROW = "88dc28d0f030c55ed4ab77ed8faf098196cb1c05df778539800c9f1243fe6b4b|team-key|1.25"
_CONNECTION_ROW = "1|warehouse|postgres|gAAAAABencrypted"


def _insert_archived_rows(stack: Stack) -> None:
    token, alias, spend = _KEY_ROW.split("|")
    stack.sql(LITELLM, f"""INSERT INTO "LiteLLM_VerificationToken" VALUES ('{token}', '{alias}', {spend})""")
    _, conn_id, conn_type, password = _CONNECTION_ROW.split("|")
    stack.sql("airflow", "INSERT INTO connection(conn_id, conn_type, password) "
              f"VALUES ('{conn_id}', '{conn_type}', '{password}')")


def _write_bucket_client(path: Path, root: str) -> None:
    path.write_text(f"""#!/bin/sh
root={root}
case "$1" in
  cat) exec cat "$root/${{2#s3/}}" ;;
  cp)
    if [ "$2" = --recursive ]; then
      mkdir -p "$root/${{4#s3/}}" && cp -R "$3." "$root/${{4#s3/}}"
    else
      [ "${{3##*/}}" != "$(cat "$root/refuse" 2>/dev/null)" ] || exit 1
      printf '%s\\n' "${{3##*/}}" >>"$root/published"
      cp "$2" "$root/${{3#s3/}}"
    fi
    ;;
esac
""", encoding="utf-8")
    path.chmod(0o755)


def _run_backup(stack: Stack, directory: Path, **environment: str):
    """The shipped backup-all.sh on the host, with its clients in containers."""
    (directory / "bucket").mkdir(exist_ok=True)
    work = directory / f"work-{uuid.uuid4().hex[:8]}"
    shutil.rmtree(directory / "backup-bin", ignore_errors=True)
    bin_dir = _write_backup_host_wrappers(stack.postgres, directory, work, inject_concurrent_ddl=False)
    _write_bucket_client(bin_dir / "mc", str(directory / "bucket"))
    if "FAIL_DUMP" in environment:
        dump = bin_dir / "pg_dump"
        dump.rename(bin_dir / "pg_dump.real")
        dump.write_text('#!/bin/sh\ncase " $* " in *" -d $FAIL_DUMP "*) exit 9 ;; esac\nexec "$0.real" "$@"\n')
        dump.chmod(0o755)
    for script in SCRIPTS.glob("*.sh"):
        shutil.copy(script, directory / script.name)
    backup = directory / "backup-all.sh"
    source = BACKUP.read_text(encoding="utf-8")
    line = 'WORK="/tmp/atlas-backup-${backup_id}"'
    assert line in source
    backup.write_text(source.replace(line, f"WORK={work}"), encoding="utf-8")
    return _run(
        "sh", str(backup), check=False, timeout=300,
        env={
            **os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "SUPABASE_DB_USER": "postgres",
            "SUPABASE_DB_PASSWORD": "restore-test-secret", "SUPABASE_DB_NAME": PRIMARY,
            "MINIO_ROOT_USER": "test-access", "MINIO_ROOT_PASSWORD": "test-secret",
            "BACKUP_MANIFEST_HMAC_KEY": MANIFEST_HMAC_KEY, "BACKUP_DEPLOYMENT_ID": DEPLOYMENT_ID,
            "BACKUP_TIMESTAMP": TIMESTAMP, "BACKUP_DATABASES": "false", **NAMES, **environment,
        },
    )


@pytest.fixture(scope="module")
def published(disposable_postgres, tmp_path_factory) -> Iterator[tuple[Stack, Path, str]]:  # noqa: F811
    """One backup of the primary, LiteLLM, Airflow and an unused TrueForge database."""
    stack = Stack(disposable_postgres)
    directory = tmp_path_factory.mktemp("published")
    stack.create("archive")
    _insert_archived_rows(stack)
    result = _run_backup(stack, directory)
    assert result.returncode == 0, result.stderr
    yield stack, directory, result.stdout
    stack.drop_all()


def _fields(path: Path) -> dict[str, str]:
    return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines())


def _assert_signed_dump(bucket: Path, artifact: str, table_count: int) -> None:
    marker = bucket / f"{artifact}.complete"
    payload, _, signature = marker.read_text().rpartition("hmac_sha256=")
    expected = hmac.new(bytes.fromhex(MANIFEST_HMAC_KEY), payload.encode(), hashlib.sha256)
    assert signature.strip() == expected.hexdigest()
    manifest = bucket / _fields(marker)["backup_id"] / f"{artifact}.manifest"
    assert _fields(marker)["manifest_sha256"] == hashlib.sha256(manifest.read_bytes()).hexdigest()
    dump = manifest.with_suffix(".dump").read_bytes()
    assert _fields(manifest)["dump_sha256"] == hashlib.sha256(dump).hexdigest()
    assert _fields(manifest)["table_count"] == str(table_count)


def test_a_backup_writes_one_verified_dump_per_existing_database(published):
    _stack, directory, stdout = published
    bucket = directory / "bucket/atlas-backups" / TIMESTAMP
    artifacts = bucket / _fields(bucket / "postgres.complete")["backup_id"]
    assert _fields(artifacts / "postgres.manifest")["service_databases"] == "litellm,airflow,trueforge"
    tables = {"postgres": 1, "postgres-litellm": 1, "postgres-airflow": 2, "postgres-trueforge": 0}
    assert sorted(path.stem for path in artifacts.glob("*.dump")) == sorted(tables)
    for artifact, table_count in tables.items():
        _assert_signed_dump(bucket, artifact, table_count)
    # postgres.complete publishes the backup, so it comes after every other marker.
    assert (directory / "bucket/published").read_text().splitlines()[-1] == "postgres.complete"
    for name in ("langfuse", "mlflow", "label_studio", "iceberg", "supavisor"):
        assert f"backup: skipping {name}: this install has no database {name}" in stdout


def test_a_failed_service_dump_fails_the_backup_and_publishes_nothing(published, tmp_path):
    stack, _directory, _stdout = published
    stack.create("live")
    result = _run_backup(stack, tmp_path, FAIL_DUMP="airflow")
    assert result.returncode == 9, result.stderr
    assert not (tmp_path / "bucket/published").exists()


@pytest.mark.parametrize("refused", ["", "postgres.complete"], ids=["published", "last-upload-fails"])
def test_local_snapshots_are_marked_only_after_the_last_upload(published, tmp_path, refused):
    stack, _directory, _stdout = published
    stack.drop_all()
    stack.postgres.create_database(PRIMARY)
    stack.sql(PRIMARY, "CREATE TABLE state(value text)")
    snapshot = _neo4j_snapshot(tmp_path / "neo4j", {})
    (tmp_path / "bucket").mkdir()
    (tmp_path / "bucket/refuse").write_text(refused)

    result = _run_backup(
        stack, tmp_path, BACKUP_TIMESTAMP=snapshot.name, BACKUP_DATABASES="true",
        BACKUP_NEO4J_SOURCE="container", BACKUP_WEAVIATE_SOURCE="disabled",
        DATABASE_NEO4J_SNAPSHOT_ROOT=str(tmp_path / "neo4j"),
    )

    assert (result.returncode == 0) is not bool(refused), result.stderr
    assert (snapshot / "publication.complete").exists() is not bool(refused)


# --- live restore ------------------------------------------------------------


def _service_rows(stack: Stack) -> tuple[str, str]:
    return (
        stack.sql(LITELLM, 'SELECT * FROM "LiteLLM_VerificationToken"'),
        stack.sql("airflow", "SELECT * FROM connection"),
    )


@pytest.fixture
def restorable(published, tmp_path) -> Iterator[tuple[Stack, Path]]:
    """A private copy of that backup, and databases with newer, different rows."""
    stack, directory, _stdout = published
    shutil.copytree(directory / "bucket", tmp_path / "bucket")
    _write_restore_clients(tmp_path)
    stack.create("live")
    yield stack, tmp_path


def _write_restore_clients(directory: Path) -> None:
    bin_dir = directory / "bin"
    bin_dir.mkdir()
    _write_bucket_client(bin_dir / "mc", "/fixture/bucket")
    # The PostgreSQL image has no OpenSSL. This is HMAC-SHA-256 from sha256sum,
    # so the restore verifies the real signatures.
    key = bytes.fromhex(MANIFEST_HMAC_KEY).ljust(64, b"\0")
    (directory / "inner-pad").write_bytes(bytes(byte ^ 0x36 for byte in key))
    (directory / "outer-pad").write_bytes(bytes(byte ^ 0x5C for byte in key))
    (bin_dir / "openssl").write_text("""#!/bin/sh
for file in "$@"; do :; done
inner=$(cat /fixture/inner-pad "$file" | sha256sum | cut -c1-64)
outer=$({ cat /fixture/outer-pad; printf "$(printf '%s' "$inner" | sed 's/../\\\\x&/g')"; } | sha256sum | cut -c1-64)
printf 'HMAC-SHA2-256= %s\n' "$outer"
""", encoding="utf-8")
    # With /fixture/break-cutover=<database>, that one cutover stops between
    # its two renames: with an error, or in a long pause for a signal.
    (bin_dir / "psql").write_text("""#!/bin/sh
broken=$(cat /fixture/break-cutover 2>/dev/null)
case " $* " in
  *" target_db=$broken "*)
    input=$(mktemp)
    cat >"$input"
    if [ -n "$broken" ] && grep -q first_rename_ok "$input"; then
      awk -v action="$(cat /fixture/break-action)" '
        /RENAME TO/ && /temp_db.*target_db/ && !done { print "\\\\set ON_ERROR_STOP on"; print action; done=1 }
        { print }
      ' "$input" | /usr/local/bin/psql "$@"
      exit
    fi
    exec /usr/local/bin/psql "$@" <"$input"
    ;;
esac
exec /usr/local/bin/psql "$@"
""", encoding="utf-8")
    for client in bin_dir.iterdir():
        client.chmod(0o755)


def _restore(stack: Stack, directory: Path, client_name: str = "", **environment: str):
    return _run_restore(
        stack.postgres, directory, PRIMARY, client_name=client_name, environment={**NAMES, **environment},
    )


def _assert_everything_is_live(stack: Stack) -> None:
    assert stack.sql(PRIMARY, "SELECT value FROM state") == "live"
    assert _service_rows(stack) == ("", "")
    assert stack.databases("atlas_rollback_%") == []
    names = "', '".join(name.replace("'", "''") for name in (PRIMARY, *OWNERS))
    allowed = f"SELECT count(*) FROM pg_database WHERE datallowconn AND datname IN ('{names}')"
    assert stack.sql("template1", allowed) == str(len(OWNERS) + 1)


def _assert_owned_and_isolated(stack: Stack, database: str, owner: str) -> None:
    foreign = (
        "SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace "
        f"AND pg_get_userbyid(relowner) <> '{owner}'"
    )
    assert stack.sql(database, foreign) == "0"
    assert stack.sql(database, "SELECT nspowner::regrole FROM pg_namespace WHERE nspname = 'public'") == owner
    # The service keeps its own rights, and no other service gets in.
    stack.sql(database, "CREATE TABLE migration(id integer); DROP TABLE migration", role=owner)
    assert all(stack.refuses(database, other) for other in OWNERS.values() if other != owner)


def test_a_restore_brings_back_service_rows_owners_and_grants(restorable):
    stack, directory = restorable
    grants = (
        "SELECT datname, pg_get_userbyid(datdba), ARRAY(SELECT unnest(datacl)::text ORDER BY 1) "
        "FROM pg_database WHERE datname !~ '^atlas_r' ORDER BY 1"
    )
    before = stack.sql("template1", grants)

    result = _restore(stack, directory)

    assert result.returncode == 0, result.stderr
    assert _service_rows(stack) == (_KEY_ROW, _CONNECTION_ROW)
    assert stack.sql(PRIMARY, "SELECT value FROM state") == "archive"
    assert stack.sql("template1", grants) == before
    for database, owner in OWNERS.items():
        _assert_owned_and_isolated(stack, database, owner)
    rollbacks = re.findall(r"retained as (atlas_rollback_\w+)", result.stdout)
    assert sorted(rollbacks) == stack.databases("atlas_rollback_%") and len(rollbacks) == 4
    assert stack.databases("atlas_restore_%") == []


def test_a_service_database_that_cannot_be_staged_leaves_every_database_live(restorable):
    stack, directory = restorable
    stack.sql("template1", "ALTER ROLE airflow_role RENAME TO renamed_role")
    try:
        result = _restore(stack, directory)
    finally:
        stack.sql("template1", "ALTER ROLE renamed_role RENAME TO airflow_role")
        stack.sql("template1", f"ALTER ROLE airflow_role PASSWORD '{ROLE_PASSWORD}'")
    assert result.returncode != 0
    assert 'role "airflow_role" does not exist' in result.stderr
    assert "phase cutover" not in result.stdout
    _assert_everything_is_live(stack)
    assert stack.databases("atlas_restore_%") == []


@pytest.mark.parametrize("broken", [LITELLM, "airflow", PRIMARY], ids=["first", "middle", "last"])
def test_one_failed_cutover_puts_every_database_back(restorable, broken):
    stack, directory = restorable
    (directory / "break-cutover").write_text(broken)
    (directory / "break-action").write_text("SELECT 1/0;")
    result = _restore(stack, directory)
    assert result.returncode != 0
    assert "CRITICAL" not in result.stderr
    _assert_everything_is_live(stack)
    # The checked copies stay, and their names are in the output.
    staged = stack.databases("atlas_restore_%")
    assert len(staged) == 4 and all(name in result.stderr for name in staged)


def test_a_signal_in_the_last_cutover_puts_every_database_back(restorable):
    stack, directory = restorable
    (directory / "break-cutover").write_text(PRIMARY)
    (directory / "break-action").write_text("SELECT pg_sleep(60);")
    client = f"atlas-restore-client-{uuid.uuid4().hex[:12]}"
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_restore, stack, directory, client)
        deadline = time.monotonic() + 80
        while PRIMARY in stack.databases("%"):
            assert time.monotonic() < deadline and not future.done()
            time.sleep(0.2)
        # The service databases are already cut over at this point.
        assert len(stack.databases("atlas_rollback_%")) == 4
        _run("docker", "kill", "--signal", "TERM", client, timeout=10)
        result = future.result(timeout=80)
    assert result.returncode != 0
    _assert_everything_is_live(stack)


def test_a_backup_without_service_dumps_still_restores(published, tmp_path):
    stack, _directory, _stdout = published
    stack.create("live")
    source = "older_source"
    stack.postgres.create_database(source)
    stack.sql(source, "CREATE TABLE state(value text); INSERT INTO state VALUES ('older')")
    _dump_database(stack.postgres, tmp_path, source)
    _write_restore_sidecar(stack.postgres, tmp_path, source, PRIMARY)
    bucket = tmp_path / "bucket/atlas-backups" / TIMESTAMP
    (bucket / ("1" * 32)).mkdir(parents=True)
    for name in ("dump", "tables", "objects", "manifest"):
        shutil.copy(tmp_path / f"postgres.{name}", bucket / ("1" * 32))
    shutil.copy(tmp_path / "postgres.complete", bucket)
    _write_restore_clients(tmp_path)

    result = _restore(stack, tmp_path)

    assert result.returncode == 0, result.stderr
    assert "has no per-service dumps; those databases stay unchanged" in result.stdout
    assert stack.sql(PRIMARY, "SELECT value FROM state") == "older"
    assert _service_rows(stack) == ("", "")
    assert len(stack.databases("atlas_rollback_%")) == 1


@pytest.mark.parametrize("case", [
    ("primary", "archive", ("", "")),
    ("litellm", "live", (_KEY_ROW, "")),
    ("litellm,airflow,litellm", "live", (_KEY_ROW, _CONNECTION_ROW)),
], ids=["primary", "one-service", "two-services"])
def test_a_restore_can_be_limited_to_named_databases(restorable, case):
    requested, primary_state, rows = case
    stack, directory = restorable
    # A damaged dump that is not requested does not block the others.
    next((directory / "bucket").rglob("postgres-trueforge.dump")).write_bytes(b"damaged")
    result = _restore(stack, directory, BACKUP_RESTORE_DATABASES=requested)
    assert result.returncode == 0, result.stderr
    assert stack.sql(PRIMARY, "SELECT value FROM state") == primary_state
    assert _service_rows(stack) == rows


@pytest.mark.parametrize("case", [
    ("mlflow", 1, "has no dump of mlflow"),
    ("nosuch", 64, "BACKUP_RESTORE_DATABASES must be"),
    ("litellm,", 64, "BACKUP_RESTORE_DATABASES must be"),
    ("*", 64, "BACKUP_RESTORE_DATABASES must be"),
], ids=["not-in-the-backup", "unknown", "empty-entry", "glob"])
def test_a_restore_refuses_names_that_it_cannot_restore(restorable, case):
    requested, status, message = case
    stack, directory = restorable
    result = _restore(stack, directory, BACKUP_RESTORE_DATABASES=requested)
    assert result.returncode == status, result.stderr
    assert message in result.stderr
    _assert_everything_is_live(stack)


def _damage(bucket: Path, damage: str) -> None:
    if damage == "missing-marker":
        (bucket / "postgres-airflow.complete").unlink()
    elif damage == "marker-of-another-database":
        shutil.copy(bucket / "postgres-litellm.complete", bucket / "postgres-airflow.complete")
        artifacts = next(path for path in bucket.iterdir() if path.is_dir())
        shutil.copy(artifacts / "postgres-litellm.manifest", artifacts / "postgres-airflow.manifest")
    elif damage == "edited-dump":
        dump = next(bucket.rglob("postgres-airflow.dump"))
        dump.write_bytes(dump.read_bytes()[:-1] + b"x")


@pytest.mark.parametrize(("damage", "message"), [
    ("missing-marker", "the airflow dump of backup 20260829_000000 is incomplete or unauthenticated"),
    ("marker-of-another-database", "backup database identity does not match target"),
    ("edited-dump", "dump checksum mismatch"),
])
def test_a_damaged_service_dump_stops_the_restore_before_staging(restorable, damage, message):
    stack, directory = restorable
    _damage(directory / "bucket/atlas-backups" / TIMESTAMP, damage)
    result = _restore(stack, directory)
    assert result.returncode == 1
    assert message in result.stderr
    assert "phase restore into" not in result.stdout
    _assert_everything_is_live(stack)
