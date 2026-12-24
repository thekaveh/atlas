#!/usr/bin/env bash
set -euo pipefail

surface="${1:-spark-connect}"
project="${PROJECT_NAME:-atlas}"
zeppelin_url="${ZEPPELIN_URL:-http://localhost:${ZEPPELIN_PORT:-63099}}"
notebook_path="services/zeppelin/notebooks/iceberg_advanced_sql.zpln"

usage() {
  cat <<'USAGE'
Usage: scripts/smoke-iceberg-advanced-sql.sh [spark-connect|zeppelin|all]

Prerequisites:
  ./start.sh --track data-eng \
    --spark-source container \
    --iceberg-rest-source container \
    --minio-source container \
    --jupyterhub-source container

For the Zeppelin surface also enable:
  --zeppelin-source container

This opt-in smoke covers Iceberg MERGE INTO, VERSION AS OF, rollback_to_snapshot,
CREATE BRANCH / spark.wap.branch, schema evolution, nested JSON/explode,
Structured Streaming from s3a://landing/ into Iceberg with checkpoints under
s3a://checkpoints/ (default bucket names; MINIO_BUCKET_ICEBERG_LANDING /
_CHECKPOINTS override them), and maintenance procedures rewrite_data_files,
expire_snapshots, and remove_orphan_files.

After a successful run it drops its two tables and deletes everything under
atlas-smoke-advanced-json/ in the landing and checkpoints buckets.
USAGE
}

require_container() {
  local name="$1" enable_flag="$2"
  if ! docker inspect "$name" >/dev/null 2>&1; then
    echo "[smoke] missing container: $name" >&2
    echo "[smoke] Enable it with ./start.sh ... $enable_flag; run $0 --help for the full prerequisite command." >&2
    return 1
  fi
}

env_value() {
  # Read one key without sourcing .env: it holds unquoted values with spaces
  # (BRAND_TAGLINE=...), which made `. ./.env` exit 127 under set -e.
  sed -n "s/^$1=//p" .env | tail -n1 | sed -e 's/\r$//' -e 's/[[:space:]]\{1,\}#.*$//' \
    -e 's/[[:space:]]*$//' -e "s/^\"\(.*\)\"$/\1/" -e "s/^'\(.*\)'$/\1/"
}

load_env_file() {
  if [[ -f .env ]]; then
    local env_project env_url env_port
    env_project="$(env_value PROJECT_NAME)"
    env_url="$(env_value ZEPPELIN_URL)"
    env_port="$(env_value ZEPPELIN_PORT)"
    project="${env_project:-$project}"
    # Precedence: .env ZEPPELIN_URL, then a shell ZEPPELIN_URL, then the .env port.
    zeppelin_url="${env_url:-${ZEPPELIN_URL:-http://localhost:${env_port:-63099}}}"
  fi
}

run_spark_connect() {
  require_container "${project}-jupyterhub" "--jupyterhub-source container"
  echo "[smoke] running advanced Iceberg SQL through Spark Connect in ${project}-jupyterhub"
  docker exec -i "${project}-jupyterhub" python - <<'PY'
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from pyspark.sql import SparkSession
from pyspark.sql.types import LongType, StringType, StructField, StructType

spark_remote = os.getenv("SPARK_REMOTE", "sc://spark-connect:15002")
spark = SparkSession.builder.remote(spark_remote).getOrCreate()

namespace = "lakehouse.atlas_smoke"
table = f"{namespace}.advanced_sql"
stream_table = f"{namespace}.advanced_stream"
run_id = uuid4().hex[:12]
landing_bucket = os.environ.get("MINIO_BUCKET_ICEBERG_LANDING", "landing")
checkpoint_bucket = os.environ.get("MINIO_BUCKET_ICEBERG_CHECKPOINTS", "checkpoints")
landing_path = f"s3a://{landing_bucket}/atlas-smoke-advanced-json/{run_id}"
checkpoint_path = f"s3a://{checkpoint_bucket}/atlas-smoke-advanced-json/{run_id}"

spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {namespace}")
spark.sql(f"DROP TABLE IF EXISTS {table} PURGE")
spark.sql(f"DROP TABLE IF EXISTS {stream_table} PURGE")

spark.sql(
    f"""
    CREATE TABLE {table} (
      id BIGINT,
      note STRING,
      metrics STRUCT<score: INT>
    )
    USING iceberg
    TBLPROPERTIES ('format-version'='2', 'write.wap.enabled'='true')
    """
)
spark.sql(
    f"""
    INSERT INTO {table}
    VALUES
      (1, 'alpha', named_struct('score', 10)),
      (2, 'bravo', named_struct('score', 20))
    """
)

initial_snapshot = spark.sql(
    f"SELECT snapshot_id FROM {table}.snapshots ORDER BY committed_at DESC LIMIT 1"
).collect()[0][0]

spark.sql(
    f"""
    MERGE INTO {table} AS t
    USING (
      SELECT 2 AS id, 'bravo-updated' AS note, named_struct('score', 25) AS metrics
      UNION ALL
      SELECT 3 AS id, 'charlie' AS note, named_struct('score', 30) AS metrics
    ) AS s
    ON t.id = s.id
    WHEN MATCHED THEN UPDATE SET note = s.note, metrics = s.metrics
    WHEN NOT MATCHED THEN INSERT (id, note, metrics) VALUES (s.id, s.note, s.metrics)
    """
)
spark.sql(f"SELECT * FROM {table} VERSION AS OF {initial_snapshot}").collect()
spark.sql(
    f"CALL lakehouse.system.rollback_to_snapshot(table => 'atlas_smoke.advanced_sql', snapshot_id => {initial_snapshot})"
).collect()
spark.sql(f"SELECT * FROM {table}").collect()

spark.sql(
    f"""
    MERGE INTO {table} AS t
    USING (SELECT 3 AS id, 'charlie' AS note, named_struct('score', 30) AS metrics) AS s
    ON t.id = s.id
    WHEN NOT MATCHED THEN INSERT (id, note, metrics) VALUES (s.id, s.note, s.metrics)
    """
)
spark.sql(f"ALTER TABLE {table} CREATE BRANCH atlas_wap")
spark.conf.set("spark.wap.branch", "atlas_wap")
spark.sql(f"INSERT INTO {table} VALUES (4, 'delta-from-wap', named_struct('score', 40))")
spark.conf.unset("spark.wap.branch")
spark.sql(f"SELECT * FROM {table} VERSION AS OF 'atlas_wap'").collect()
spark.sql("CALL lakehouse.system.fast_forward('atlas_smoke.advanced_sql', 'main', 'atlas_wap')").collect()
spark.sql(f"ALTER TABLE {table} DROP BRANCH atlas_wap")

spark.sql(f"ALTER TABLE {table} ADD COLUMN quality STRING")
spark.sql(f"INSERT INTO {table} VALUES (5, 'echo', named_struct('score', 50), 'accepted')")
spark.sql(
    """
    SELECT payload.id, event.kind, event.score
    FROM (
      SELECT from_json(
        raw,
        'id BIGINT, events ARRAY<STRUCT<kind: STRING, score: INT>>'
      ) AS payload
      FROM VALUES ('{"id": 6, "events": [{"kind": "nested", "score": 60}]}') AS raw_events(raw)
    )
    LATERAL VIEW explode(payload.events) exploded AS event
    """
).collect()

spark.sql(
    f"""
    CREATE TABLE {stream_table} (
      id BIGINT,
      event STRING
    )
    USING iceberg
    TBLPROPERTIES ('format-version'='2')
    """
)
spark.createDataFrame([(101, "landing-a"), (102, "landing-b")], ["id", "event"]).write.mode(
    "overwrite"
).json(landing_path)
schema = StructType(
    [
        StructField("id", LongType(), False),
        StructField("event", StringType(), True),
    ]
)
query = (
    spark.readStream.schema(schema)
    .json(landing_path)
    .writeStream.format("iceberg")
    .outputMode("append")
    .option("checkpointLocation", checkpoint_path)
    .trigger(availableNow=True)
    .toTable(stream_table)
)
try:
    if not query.awaitTermination(120):
        raise TimeoutError("Iceberg streaming query did not finish within 120 seconds")
finally:
    query.stop()
assert spark.table(stream_table).count() >= 2

spark.sql("CALL lakehouse.system.rewrite_data_files(table => 'atlas_smoke.advanced_sql')").collect()
# The default older_than is five days ago, so it would keep every snapshot made
# here. A cutoff one day ahead covers them in any Spark session time zone.
cutoff = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
before = spark.sql(f"SELECT count(*) FROM {table}.snapshots").collect()[0][0]
spark.sql(
    "CALL lakehouse.system.expire_snapshots(table => 'atlas_smoke.advanced_sql', "
    f"older_than => TIMESTAMP '{cutoff}', retain_last => 1)"
).collect()
after = spark.sql(f"SELECT count(*) FROM {table}.snapshots").collect()[0][0]
assert after < before, (before, after)
spark.sql(
    "CALL lakehouse.system.remove_orphan_files(table => 'atlas_smoke.advanced_sql', dry_run => true, prefix_listing => true)"
).collect()
spark.sql(f"DROP TABLE IF EXISTS {table} PURGE")
spark.sql(f"DROP TABLE IF EXISTS {stream_table} PURGE")

# No endpoint: a managed SPARK_REMOTE can carry a token (sc://host/;token=...).
print("[smoke] Spark Connect advanced Iceberg SQL passed")
PY
}

run_zeppelin() {
  require_container "${project}-zeppelin" "--zeppelin-source container"
  if [[ ! -f "$notebook_path" ]]; then
    echo "[smoke] missing Zeppelin notebook artifact: $notebook_path" >&2
    return 1
  fi
  echo "[smoke] importing and running Zeppelin notebook at ${zeppelin_url}"
  python3 - "$zeppelin_url" "$notebook_path" <<'PY'
import json
import sys
import time
import urllib.error
import urllib.request

zeppelin_url = sys.argv[1].rstrip("/")
notebook_path = sys.argv[2]


def request(method, path, payload=None):
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{zeppelin_url}{path}",
        data=body,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        data = response.read().decode("utf-8")
    return json.loads(data) if data else {}


with open(notebook_path, encoding="utf-8") as fh:
    note = json.load(fh)
note["name"] = f"{note['name']} smoke {int(time.time())}"

created = request("POST", "/api/notebook/import", note)
if created.get("status") != "OK":
    raise SystemExit(f"failed to import Zeppelin note: {created}")
note_id = created["body"]
try:
    run = request("POST", f"/api/notebook/job/{note_id}")
    if run.get("status") != "OK":
        raise SystemExit(f"failed to start Zeppelin note: {run}")
    deadline = time.time() + 600
    while time.time() < deadline:
        status = request("GET", f"/api/notebook/job/{note_id}")
        body = status.get("body", [])
        # Zeppelin 0.12 returns {"paragraphs": [...]}; older builds a list.
        paragraphs = body.get("paragraphs", []) if isinstance(body, dict) else body
        states = {item.get("status") for item in paragraphs}
        if states and states <= {"FINISHED"}:
            break
        if states & {"ERROR", "ABORT", "CANCELED"}:
            raise SystemExit(f"Zeppelin note failed: {status}")
        time.sleep(5)
    else:
        raise SystemExit("timed out waiting for Zeppelin note")
    exported = request("GET", f"/api/notebook/export/{note_id}")
    text = json.dumps(exported)
    if "ERROR" in text:
        raise SystemExit(f"Zeppelin exported note contains ERROR: {text[:2000]}")
finally:
    try:
        request("DELETE", f"/api/notebook/{note_id}")
    except urllib.error.URLError:
        pass

print("[smoke] Zeppelin advanced Iceberg SQL passed through standalone Spark")
PY
}

delete_smoke_prefixes() {
  local mc_image landing checkpoints bucket user="" pass=""
  require_container "${project}-minio" "--minio-source container"
  require_container "${project}-minio-init" "--minio-source container"
  mc_image="$(docker inspect -f '{{.Config.Image}}' "${project}-minio-init")"
  if [[ -f .env ]]; then
    user="$(env_value MINIO_ROOT_USER)"
    pass="$(env_value MINIO_ROOT_PASSWORD)"
    landing="$(env_value MINIO_BUCKET_ICEBERG_LANDING)"
    checkpoints="$(env_value MINIO_BUCKET_ICEBERG_CHECKPOINTS)"
  fi
  if [[ -z "$user" || -z "$pass" ]]; then
    echo "[smoke] cannot delete the smoke objects: no MINIO_ROOT_USER or MINIO_ROOT_PASSWORD in $PWD/.env" >&2
    return 1
  fi
  landing="${landing:-landing}"
  checkpoints="${checkpoints:-checkpoints}"
  # The prefix is fixed and a bucket must be a plain name, so a wrong .env value
  # stops here and never widens the delete to a whole bucket.
  for bucket in "$landing" "$checkpoints"; do
    if [[ ! "$bucket" =~ ^[a-z0-9][a-z0-9.-]+[a-z0-9]$ ]]; then
      echo "[smoke] not deleting anything: '$bucket' is not a bucket name" >&2
      return 1
    fi
  done
  echo "[smoke] deleting atlas-smoke-advanced-json/ in ${landing} and ${checkpoints}"
  # Root keys go on stdin, not argv: argv is readable with ps and docker top.
  # shellcheck disable=SC2016 # the program expands its variables in the container
  printf '%s\n%s\n' "$user" "$pass" | docker run --rm -i --network "container:${project}-minio" \
    --entrypoint sh "$mc_image" -c '
      set -eu
      mc alias set local http://localhost:9000 >/dev/null
      for bucket in "$@"; do
        target="local/${bucket:?}/atlas-smoke-advanced-json/"
        mc rm --recursive --force "$target" >/dev/null
        left="$(mc ls --recursive "$target")"
        if [ -n "$left" ]; then
          echo "[smoke] objects remain under $target" >&2
          exit 1
        fi
      done' sh "$landing" "$checkpoints"
}

load_env_file
case "$surface" in
  spark-connect)
    run_spark_connect
    delete_smoke_prefixes
    ;;
  zeppelin)
    run_zeppelin
    delete_smoke_prefixes
    ;;
  all)
    run_spark_connect
    run_zeppelin
    delete_smoke_prefixes
    ;;
  -h|--help|help)
    usage
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac
