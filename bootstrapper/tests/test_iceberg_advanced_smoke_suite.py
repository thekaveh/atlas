from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "smoke-iceberg-advanced-sql.sh"
JUPYTER_NOTEBOOK = (
    ROOT / "services" / "jupyterhub" / "build" / "notebooks" / "12_iceberg_advanced_sql.ipynb"
)
ZEPPELIN_NOTEBOOK = ROOT / "services" / "zeppelin" / "notebooks" / "iceberg_advanced_sql.zpln"
SPARK_README = ROOT / "services" / "spark" / "README.md"
ZEPPELIN_README = ROOT / "services" / "zeppelin" / "README.md"
JUPYTER_README = ROOT / "services" / "jupyterhub" / "README.md"
CONTRACT_DOC = ROOT / "docs" / "operations" / "iceberg-advanced-smoke.md"


ADVANCED_TOKENS = [
    "MERGE INTO",
    "VERSION AS OF",
    "rollback_to_snapshot",
    "rewrite_data_files",
    "expire_snapshots",
    "remove_orphan_files",
    "CREATE BRANCH",
    "spark.wap.branch",
    "ADD COLUMN",
    "readStream",
    "writeStream.format(\"iceberg\")",
    "checkpointLocation",
    "s3a://landing/",
    "s3a://checkpoints/",
]


def _notebook_text(path: Path) -> str:
    notebook = json.loads(path.read_text(encoding="utf-8"))
    assert notebook["nbformat"] == 4
    assert notebook["nbformat_minor"] >= 5
    assert all("id" in cell for cell in notebook["cells"])
    return "\n".join(
        "".join(cell.get("source", []))
        for cell in notebook["cells"]
        if cell.get("cell_type") in {"markdown", "code"}
    )


def test_opt_in_smoke_script_covers_spark_connect_and_zeppelin_surfaces() -> None:
    script = SCRIPT.read_text(encoding="utf-8")

    assert script.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in script
    # The prerequisites name the documented start.sh flags, not a shell-env
    # prefix (which does not configure the bootstrapper).
    assert "--spark-source container" in script
    assert "--iceberg-rest-source container" in script
    assert "--minio-source container" in script
    assert "--zeppelin-source container" in script
    assert 'require_container "${project}-zeppelin" "--zeppelin-source container"' in script
    assert 'require_container "${project}-jupyterhub" "--jupyterhub-source container"' in script
    # A managed SPARK_REMOTE can carry a token; the smoke never prints it.
    assert "passed via" not in script
    assert "spark-connect" in script
    assert "zeppelin" in script
    assert '${PROJECT_NAME:-atlas}' in script
    assert '${ZEPPELIN_PORT:-63099}' in script
    assert '${ZEPPELIN_PORT:-63082}' not in script
    assert '${project}-jupyterhub' in script
    assert '${project}-zeppelin' in script
    assert "run_spark_connect" in script
    assert "run_zeppelin" in script
    assert "all" in script

    for token in ADVANCED_TOKENS:
        assert token in script


def test_spark_connect_notebook_exercises_advanced_iceberg_capabilities() -> None:
    text = _notebook_text(JUPYTER_NOTEBOOK)

    assert "Spark Connect" in text
    assert "SparkSession.builder.remote" in text
    assert "sc://spark-connect:15002" in text
    assert "atlas_smoke" in text
    assert "bronze" not in text
    assert "silver" not in text
    assert "gold" not in text

    for token in ADVANCED_TOKENS:
        assert token in text


def test_zeppelin_notebook_exercises_same_contract_without_spark_connect() -> None:
    notebook = json.loads(ZEPPELIN_NOTEBOOK.read_text(encoding="utf-8"))
    text = "\n".join(paragraph.get("text", "") for paragraph in notebook["paragraphs"])

    assert "%spark.sql" in text
    assert "spark://spark-master:7077" in text
    assert "Spark Connect" not in text
    assert "spark.remote" not in text
    assert "atlas_smoke" in text

    for token in ADVANCED_TOKENS:
        assert token in text


def test_docs_describe_no_new_service_contract_and_opt_in_validation() -> None:
    combined = "\n".join(
        path.read_text(encoding="utf-8")
        for path in [SPARK_README, ZEPPELIN_README, JUPYTER_README, CONTRACT_DOC]
    )

    for expected in [
        "scripts/smoke-iceberg-advanced-sql.sh",
        "SPARK_SOURCE=container",
        "ICEBERG_REST_SOURCE=container",
        "MINIO_SOURCE=container",
        "No new service",
        "no new SOURCE",
        "no new port",
        "data-eng",
        "all",
        "Spark Connect",
        "Zeppelin",
        "MERGE INTO",
        "Structured Streaming",
        "s3a://landing/",
        "s3a://checkpoints/",
    ]:
        assert expected in combined


def test_existing_service_topology_remains_unchanged_for_smoke_suite() -> None:
    spark_manifest = yaml.safe_load((ROOT / "services" / "spark" / "service.yml").read_text())
    zeppelin_manifest = yaml.safe_load((ROOT / "services" / "zeppelin" / "service.yml").read_text())
    jupyter_manifest = yaml.safe_load((ROOT / "services" / "jupyterhub" / "service.yml").read_text())

    assert {source["id"] for source in spark_manifest["sources"]["options"]} == {
        "container",
        "disabled",
    }
    assert {source["id"] for source in zeppelin_manifest["sources"]["options"]} == {
        "container",
        "disabled",
    }
    assert {source["id"] for source in jupyter_manifest["sources"]["options"]} == {
        "container",
        "disabled",
    }
    assert spark_manifest["category"] == "data"
    assert zeppelin_manifest["category"] == "apps"
    assert jupyter_manifest["category"] == "apps"
    assert "iceberg-rest" in spark_manifest["depends_on"]["optional"]
    assert "spark" in zeppelin_manifest["depends_on"]["required"]
    assert "spark" in jupyter_manifest["depends_on"]["optional"]


def _streaming_completion_source(surface: str) -> str:
    if surface == "script":
        return SCRIPT.read_text().split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    if surface == "jupyter":
        notebook = json.loads(JUPYTER_NOTEBOOK.read_text())
        cells = ["".join(cell.get("source", [])) for cell in notebook["cells"]]
    else:
        notebook = json.loads(ZEPPELIN_NOTEBOOK.read_text())
        cells = [p["text"].split("\n", 1)[-1] for p in notebook["paragraphs"]]
    return next(cell for cell in cells if "awaitTermination" in cell)


def _streaming_completion_tail(source: str) -> ast.Module:
    body = ast.parse(source).body
    creation = next(
        i for i, node in enumerate(body)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "query" for target in node.targets)
    )
    # Run the real wait and verification after query creation, never the Spark
    # imports, SQL, table writes, connection setup or later maintenance calls.
    return ast.Module(body=body[creation + 1:creation + 3], type_ignores=[])


class _CompletionQuery:
    def __init__(self, outcome):
        self.outcome = outcome
        self.active = True
        self.stop_calls = 0
        self.waits = []

    def awaitTermination(self, seconds):
        self.waits.append(seconds)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        self.active = not self.outcome
        return self.outcome

    def stop(self):
        self.stop_calls += 1
        self.active = False


@pytest.mark.parametrize("surface", ["jupyter", "zeppelin", "script"])
@pytest.mark.parametrize("outcome", [True, False, RuntimeError("owned query failed")])
def test_streaming_completion_stops_owned_query_and_rejects_timeout(surface, outcome):
    query, verified = _CompletionQuery(outcome), []

    def table(name):
        verified.append(name)
        return SimpleNamespace(show=lambda **kwargs: None, count=lambda: 2)

    namespace = {"query": query, "spark": SimpleNamespace(table=table),
                 "stream_table": "owned-test-table"}
    code = compile(_streaming_completion_tail(_streaming_completion_source(surface)), surface, "exec")
    if outcome is True:
        exec(code, namespace)
        assert len(verified) == 1
    else:
        expected = TimeoutError if outcome is False else RuntimeError
        with pytest.raises(expected):
            exec(code, namespace)
        assert verified == []
    assert query.waits == [120] and query.stop_calls == 1 and not query.active


def _zeppelin_paragraphs() -> list[str]:
    notebook = json.loads(ZEPPELIN_NOTEBOOK.read_text(encoding="utf-8"))
    return [paragraph["text"] for paragraph in notebook["paragraphs"]]


def test_smoke_surfaces_purge_tables_and_expire_with_older_than() -> None:
    zeppelin = "\n".join(_zeppelin_paragraphs())
    for text in (SCRIPT.read_text(), _notebook_text(JUPYTER_NOTEBOOK), zeppelin):
        drops = [line for line in text.splitlines() if "DROP TABLE IF EXISTS" in line]
        assert len(drops) == 4
        assert all('PURGE")' in line for line in drops)
        assert "older_than" in text and "retain_last" in text
    # The notebook has no key for the landing and checkpoints buckets, so the
    # MinIO expiry rule removes its files (#2309).
    assert "FileSystem" not in _notebook_text(JUPYTER_NOTEBOOK)
    assert "getFileSystem" in zeppelin


def _maintenance_source(surface: str) -> str:
    if surface == "script":
        source = SCRIPT.read_text().split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        return source[source.index('spark.sql("CALL lakehouse.system.rewrite_data_files'):]
    if surface == "jupyter":
        cells = ["".join(c["source"]) for c in json.loads(JUPYTER_NOTEBOOK.read_text())["cells"]]
        return next(cell for cell in cells if "rewrite_data_files" in cell)
    return next(p for p in _zeppelin_paragraphs() if "rewrite_data_files" in p).split("\n", 1)[1]


class _MaintenanceSpark:
    """Records SQL. expire_snapshots leaves `kept` of five snapshots."""

    def __init__(self, kept: int):
        self.statements, self.kept, self.snapshots = [], kept, 5

    def sql(self, statement):
        self.statements.append(statement)
        if "expire_snapshots" in statement:
            self.snapshots = self.kept
        return SimpleNamespace(collect=lambda: [[self.snapshots]], show=lambda **kwargs: None)


def _run_maintenance(surface: str, spark: _MaintenanceSpark) -> None:
    namespace = {"spark": spark, "datetime": datetime, "timedelta": timedelta, "timezone": timezone,
                 "table": "lakehouse.atlas_smoke.advanced_sql",
                 "stream_table": "lakehouse.atlas_smoke.advanced_stream"}
    exec(compile(_maintenance_source(surface), surface, "exec"), namespace)


@pytest.mark.parametrize("surface", ["script", "jupyter", "zeppelin"])
def test_maintenance_expires_fresh_snapshots_then_purges_both_tables(surface) -> None:
    spark = _MaintenanceSpark(kept=1)
    _run_maintenance(surface, spark)

    order = ["rewrite_data_files", ".snapshots", "expire_snapshots", ".snapshots", "remove_orphan_files",
             "atlas_smoke.advanced_sql PURGE", "atlas_smoke.advanced_stream PURGE"]
    assert len(spark.statements) == len(order)
    assert all(token in statement for token, statement in zip(order, spark.statements))
    cutoff = re.search(r"older_than => TIMESTAMP '([^']+)'", spark.statements[2]).group(1)
    ahead = datetime.fromisoformat(cutoff) - datetime.now(timezone.utc).replace(tzinfo=None)
    # More than the largest UTC offset, so the session time zone cannot matter.
    assert ahead > timedelta(hours=14)


@pytest.mark.parametrize("surface", ["script", "jupyter", "zeppelin"])
def test_maintenance_fails_when_no_snapshot_expires(surface) -> None:
    spark = _MaintenanceSpark(kept=5)
    with pytest.raises(AssertionError):
        _run_maintenance(surface, spark)
    assert not [statement for statement in spark.statements if "DROP TABLE" in statement]


_FAKE_DOCKER = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_LOG/docker"
case "$1" in
  inspect) [[ "$2" != -f ]] || echo fake/mc:pinned ;;
  run)
    # Run the script's real in-container program against the fake mc.
    while [[ "$1" != -c ]]; do shift; done
    program="$2"; shift 2
    tee "$FAKE_LOG/stdin" | sh -c "$program" "$@" ;;
  *) cat > /dev/null ;;
esac
"""
_FAKE_MC = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_LOG/mc"
case "$1" in
  alias) cat > /dev/null ;;
  rm) exit "${FAKE_RM_STATUS:-0}" ;;
  ls) printf '%s' "${FAKE_LEFT:-}" ;;
esac
"""
_CREDENTIALS = "MINIO_ROOT_USER=fake-root\nMINIO_ROOT_PASSWORD='fake pass$word'\n"


def _run_smoke(tmp_path: Path, env_file: str, surface: str = "spark-connect", **extra: str):
    """Run the real script with fake docker, mc and python3; return it and the logs."""
    logs, tools = tmp_path / "logs", tmp_path / "bin"
    logs.mkdir()
    tools.mkdir()
    fakes = {"docker": _FAKE_DOCKER, "mc": _FAKE_MC, "python3": "#!/bin/sh\ncat > /dev/null\n"}
    for name, body in fakes.items():
        (tools / name).write_text(body)
        (tools / name).chmod(0o755)
    note = tmp_path / "services" / "zeppelin" / "notebooks" / ZEPPELIN_NOTEBOOK.name
    note.parent.mkdir(parents=True)
    note.write_text("{}")
    (tmp_path / ".env").write_text("PROJECT_NAME=demo\n" + env_file)
    result = subprocess.run(
        ["bash", str(SCRIPT), surface], cwd=tmp_path, capture_output=True, text=True, timeout=60,
        env={"PATH": f"{tools}:{os.environ['PATH']}", "FAKE_LOG": str(logs), **extra},
    )
    return result, {name: (logs / name).read_text() if (logs / name).exists() else ""
                    for name in ("docker", "mc", "stdin")}


def _deleted(logs: dict[str, str]) -> list[str]:
    return [line.split()[-1] for line in logs["mc"].splitlines() if line.startswith("rm ")]


@pytest.mark.parametrize("surface", ["spark-connect", "zeppelin", "all"])
def test_script_deletes_the_smoke_prefixes_once_with_keys_on_stdin(tmp_path, surface) -> None:
    result, logs = _run_smoke(tmp_path, _CREDENTIALS, surface)

    assert result.returncode == 0, result.stderr
    assert _deleted(logs) == ["local/landing/atlas-smoke-advanced-json/",
                              "local/checkpoints/atlas-smoke-advanced-json/"]
    assert "--network container:demo-minio --entrypoint sh fake/mc:pinned" in logs["docker"]
    assert logs["stdin"] == "fake-root\nfake pass$word\n"
    everywhere_else = logs["docker"] + logs["mc"] + result.stdout + result.stderr
    assert "fake-root" not in everywhere_else and "fake pass" not in everywhere_else


@pytest.mark.parametrize("value, landing", [("", "landing"), ("''", "landing"), ("raw.zone-1", "raw.zone-1")])
def test_script_uses_the_default_bucket_when_the_variable_is_empty(tmp_path, value, landing) -> None:
    result, logs = _run_smoke(tmp_path, f"{_CREDENTIALS}MINIO_BUCKET_ICEBERG_LANDING={value}\n")

    assert result.returncode == 0, result.stderr
    assert _deleted(logs) == [f"local/{landing}/atlas-smoke-advanced-json/",
                              "local/checkpoints/atlas-smoke-advanced-json/"]


@pytest.mark.parametrize("name", ["MINIO_BUCKET_ICEBERG_LANDING", "MINIO_BUCKET_ICEBERG_CHECKPOINTS"])
@pytest.mark.parametrize("value", ["/", "landing/", "..", "'  '", "a b", "lakehouse/x", "$(id)", "x;id"])
def test_script_deletes_nothing_when_a_bucket_name_is_not_a_plain_name(tmp_path, name, value) -> None:
    result, logs = _run_smoke(tmp_path, f"{_CREDENTIALS}{name}={value}\n")

    assert result.returncode == 1
    assert "not deleting anything" in result.stderr
    assert logs["mc"] == "" and "run --rm" not in logs["docker"]


@pytest.mark.parametrize("env_file", ["", "MINIO_ROOT_USER=fake-root\n", "MINIO_ROOT_PASSWORD=fake\n"])
def test_script_deletes_nothing_without_root_credentials(tmp_path, env_file) -> None:
    result, logs = _run_smoke(tmp_path, env_file)

    assert result.returncode == 1
    assert "cannot delete the smoke objects" in result.stderr
    assert logs["mc"] == ""


@pytest.mark.parametrize("failure", [{"FAKE_RM_STATUS": "1"}, {"FAKE_LEFT": "leftover.json"}])
def test_script_fails_when_the_prefix_delete_does_not_finish(tmp_path, failure) -> None:
    result, _ = _run_smoke(tmp_path, _CREDENTIALS, **failure)
    assert result.returncode == 1


def _zeppelin_run_folders(environ: dict[str, str]) -> dict[str, str]:
    """Evaluate the note's real path settings, without its PySpark imports."""
    source = next(p for p in _zeppelin_paragraphs() if "readStream" in p).split("\n", 1)[1]
    wanted = {"run_id", "landing_bucket", "checkpoint_bucket", "landing_path", "checkpoint_path"}
    settings = [node for node in ast.parse(source).body
                if isinstance(node, ast.Assign) and node.targets[0].id in wanted]
    namespace = {"uuid4": uuid4, "os": SimpleNamespace(environ=environ)}
    exec(compile(ast.Module(settings, []), "zeppelin", "exec"), namespace)
    return {name: namespace[name] for name in ("landing_path", "checkpoint_path")}


def _delete_with_zeppelin(folders: dict[str, str]) -> list[tuple[str, bool]]:
    deleted = []

    class HadoopPath:
        def __init__(self, target):
            self.target = target

        def getFileSystem(self, _conf):
            return SimpleNamespace(delete=lambda path, recursive: deleted.append((path.target, recursive)))

    hadoop = SimpleNamespace(fs=SimpleNamespace(Path=HadoopPath))
    spark = SimpleNamespace(
        _jvm=SimpleNamespace(org=SimpleNamespace(apache=SimpleNamespace(hadoop=hadoop))),
        _jsc=SimpleNamespace(hadoopConfiguration=lambda: None),
    )
    paragraph = _zeppelin_paragraphs()[-1]
    assert paragraph.startswith("%spark.pyspark\n")
    try:
        exec(compile(paragraph.split("\n", 1)[1], "zeppelin", "exec"), {"spark": spark, **folders})
    except (NameError, ValueError):
        assert deleted == []
        raise
    return deleted


def test_zeppelin_deletes_only_the_folders_of_its_own_run() -> None:
    folders = _zeppelin_run_folders({})
    assert folders["landing_path"].startswith("s3a://landing/atlas-smoke-advanced-json/")
    assert _delete_with_zeppelin(folders) == [(folders["landing_path"], True), (folders["checkpoint_path"], True)]


@pytest.mark.parametrize("name", ["MINIO_BUCKET_ICEBERG_LANDING", "MINIO_BUCKET_ICEBERG_CHECKPOINTS"])
def test_zeppelin_refuses_an_empty_bucket_variable(name) -> None:
    with pytest.raises(ValueError, match="not a smoke run folder"):
        _delete_with_zeppelin(_zeppelin_run_folders({name: ""}))


@pytest.mark.parametrize("folders", [
    {"landing_path": "s3a://landing/", "checkpoint_path": "s3a://checkpoints/"},
    {"landing_path": "s3a://landing/atlas-smoke-advanced-json/", "checkpoint_path": ""},
])
def test_zeppelin_refuses_a_path_that_is_not_a_run_folder(folders) -> None:
    with pytest.raises(ValueError, match="not a smoke run folder"):
        _delete_with_zeppelin(folders)


def test_zeppelin_deletes_nothing_when_the_streaming_paragraph_did_not_run() -> None:
    with pytest.raises(NameError):
        _delete_with_zeppelin({})
