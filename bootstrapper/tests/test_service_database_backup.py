"""The backup dumps every per-service database (#1363).

The live tests run the shipped scripts against a disposable PostgreSQL. They
create the databases with the shipped ``ensure_database`` function, so owners
and grants are the ones of a real install.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import hashlib
import hmac
import os
from pathlib import Path
import re
import shutil
import subprocess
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
    _run,
    _write_backup_host_wrappers,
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
