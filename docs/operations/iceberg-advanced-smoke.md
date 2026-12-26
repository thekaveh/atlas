# 7.4. Iceberg Advanced Smoke

This opt-in smoke test checks advanced Iceberg operations on the existing
data-eng services. It adds no infrastructure.

## 1. Scope

- No new service, no new SOURCE, no new port, no new Kong route, and no new
  wizard step.
- Tracks: `data-eng` and `all`.
- Existing services: Spark, Iceberg REST, MinIO, JupyterHub, and optionally
  Zeppelin.
- Categories stay unchanged: Spark and Iceberg REST are `data`; JupyterHub and
  Zeppelin are `apps`; MinIO remains `data`.
- The smoke uses isolated `lakehouse.atlas_smoke` objects. It does not create
  `bronze`, `silver`, or `gold` namespaces because downstream projects own
  their medallion layout.

## 2. Start The Required Stack

```bash
./start.sh --track data-eng \
  --spark-source container \
  --iceberg-rest-source container \
  --minio-source container \
  --jupyterhub-source container
```

For the Zeppelin surface, add `--zeppelin-source container` to the same command.

## 3. Run The Smoke

Spark Connect path:

```bash
scripts/smoke-iceberg-advanced-sql.sh spark-connect
```

Zeppelin standalone Spark path:

```bash
scripts/smoke-iceberg-advanced-sql.sh zeppelin
```

Both:

```bash
scripts/smoke-iceberg-advanced-sql.sh all
```

Run the script from the Atlas root. It reads `PROJECT_NAME` from `.env`; the
shell value is a fallback, then `atlas`. The Spark Connect surface runs inside
`<PROJECT_NAME>-jupyterhub` against `sc://spark-connect:15002`. The Zeppelin surface imports
`services/zeppelin/notebooks/iceberg_advanced_sql.zpln` through the Zeppelin REST
API and runs it with Zeppelin's seeded standalone Spark interpreter at
`spark://spark-master:7077`.

Each streaming wait uses a 120-second timeout. An unfinished query fails the
step instead of continuing to result verification. Every exit from the wait
calls `stop()` on that run's query. Cleanup is a separate Spark call and can
take longer than the wait.

## 4. Capabilities Covered

- `MERGE INTO` row-level upsert against an Iceberg format-version 2 table.
- Snapshot metadata and `VERSION AS OF` time travel.
- `CALL lakehouse.system.rollback_to_snapshot(...)`.
- `ALTER TABLE ... CREATE BRANCH` plus `spark.wap.branch` writes and
  `fast_forward`.
- `ALTER TABLE ... ADD COLUMN` schema evolution.
- Nested JSON parsing with `from_json` and `explode`.
- File-source Structured Streaming from `s3a://landing/...` into Iceberg with
  `writeStream.format("iceberg")` and `checkpointLocation` under
  `s3a://checkpoints/...`.
- Maintenance procedures: `rewrite_data_files`, `expire_snapshots`, and
  `remove_orphan_files`. The expiry uses a cutoff one day ahead, because the
  default keeps every snapshot of the last five days. The step fails if no
  snapshot expires.
- Cleanup: every surface drops its two tables with `PURGE`, which also deletes
  their files. The streaming files under `atlas-smoke-advanced-json/` in the
  `landing` and `checkpoints` buckets depend on the surface.

| Surface | Who deletes the streaming files |
|---|---|
| Script, any surface | The script, with the MinIO root keys from `.env`. It clears the whole folder, including files of earlier runs, and fails if an object remains. |
| Zeppelin note in the UI | The last paragraph deletes the files of its own run. An empty folder marker stays until the expiry rule removes it. |
| JupyterHub notebook in the UI | The MinIO expiry rule, after `MINIO_ICEBERG_SMOKE_RETENTION_DAYS` days (default 1). The notebook's key has no access to these buckets. With `0` there is no rule, and the files stay until the script runs. |

A run that fails keeps its tables and files, so you can inspect them. The next
script run removes them. Do not run two surfaces at the same time: they share the
tables, and the script deletes the folder for all runs.

Result of each maintenance procedure in the run of 2026-12-26 (Spark 4.1.2,
Iceberg 1.11.0, linux/arm64, a fresh `data-eng` stack):

| Procedure | Spark Connect | Zeppelin | Notebook 12 | Scenario family |
|---|---|---|---|---|
| `rewrite_data_files` | pass | pass | pass: 5 files became 1, 0 failed | not mapped |
| `expire_snapshots` | pass | pass | pass: 6 data files, 6 manifests and 5 manifest lists deleted | not mapped |
| `remove_orphan_files` | pass (dry run) | pass (dry run) | pass (dry run): no orphan file | not mapped |

`SparkCatalog` suffices for these three procedures: none of them asked for
`SparkSessionCatalog`. The smoke calls `remove_orphan_files` with
`dry_run => true`, so the run does not show that the procedure deletes files. The
scenario families belong to data-eng-lab, and this repository does not list them.

Before #1450 the smoke dropped its tables without `PURGE`. The files of those
runs stay under `atlas_smoke/` in the `lakehouse` bucket. After an upgrade,
delete that folder once in the MinIO console, when no smoke is running.

## 5. Notebook Surfaces

- JupyterHub: `services/jupyterhub/build/notebooks/12_iceberg_advanced_sql.ipynb`
  is the Spark Connect reference.
- Zeppelin: `services/zeppelin/notebooks/iceberg_advanced_sql.zpln` is the
  standalone Spark reference.

Both surfaces are kept because Spark Connect and Zeppelin's Spark-submit
interpreter use different runtime paths. They share the Iceberg REST catalog,
the MinIO warehouse and the Spark image.

## 6. CI Posture

Normal CI stays static and hermetic.
`bootstrapper/tests/test_iceberg_advanced_smoke_suite.py` checks that the
script, notebooks, docs, advanced operations, S3A landing and checkpoint paths
and the no-new-service topology contract are present. It also executes each
surface's streaming completion code with test doubles to check success,
timeout, and exception cleanup. An operator runs the live smoke explicitly,
because it needs the data-eng stack to be up.
