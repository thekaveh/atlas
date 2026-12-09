# 5.2.20. Apache Iceberg REST Catalog

## 1. Overview

Apache Iceberg REST Catalog provides Atlas' table catalog for the data-engineering lakehouse path. It stores Iceberg catalog metadata in Supabase Postgres through Iceberg's JDBC catalog implementation and points table data at MinIO.

## 2. Access

In-stack clients use `http://iceberg-rest:8181`. Atlas does not publish the catalog on the host. The API has no Atlas authentication and accepts cross-site `text/plain` POSTs. If the port were published, even on loopback, a web page in your browser could rename tables. `ICEBERG_REST_PORT` stays reserved in the port block.

To reach the catalog from the host, publish the port with a Compose overlay listed under `compose_overlays` ([consumer manifest §5](../../docs/reference/consumer-manifest.md#5-compose_overlays)). The published catalog accepts cross-site writes, so use it only on a trusted workstation.

```yaml
services:
  iceberg-rest:
    ports:
      - "127.0.0.1:${ICEBERG_REST_PORT}:8181"
```

## 3. Configuration

- `ICEBERG_REST_SOURCE=disabled` keeps the catalog off by default.
- `ICEBERG_REST_SOURCE=container` runs the REST catalog and its Postgres init companion.
- `ICEBERG_REST_PORT` is assigned by the topology port allocator.
- `ICEBERG_DB_USER` and `ICEBERG_DB_PASSWORD` define the dedicated Supabase Postgres role.
- `ICEBERG_REST_POSTGRES_JDBC_VERSION` and `ICEBERG_REST_POSTGRES_JDBC_SHA512` pin the PostgreSQL JDBC driver; change them together.
- `MINIO_BUCKET_ICEBERG_LAKEHOUSE`, `MINIO_BUCKET_ICEBERG_JARS`, `MINIO_BUCKET_ICEBERG_CHECKPOINTS`, and `MINIO_BUCKET_ICEBERG_LANDING` define the lakehouse buckets created by `minio-init`.

## 4. Architecture & Wiring

`supabase-db-init` creates the `iceberg` database and role (`services/supabase/db/scripts/05-scoped-roles.sh`). `iceberg-rest-init` checks the login before `iceberg-rest` starts. `iceberg-rest` then exposes the Apache Iceberg REST API backed by Supabase JDBC catalog metadata and MinIO object storage.

The catalog warehouse is `s3://${MINIO_BUCKET_ICEBERG_LAKEHOUSE}/` (default `s3://lakehouse/`). The catalog reads and writes it through `S3FileIO` at `http://minio:9000` with the `iceberg` MinIO service account (`MINIO_ICEBERG_ACCESS_KEY`). Spark, Trino, Airflow, JupyterHub and Zeppelin derive their warehouse from the same variable.

To exercise MERGE, time travel, branching, schema evolution, streaming and maintenance procedures against a running catalog, run the opt-in `scripts/smoke-iceberg-advanced-sql.sh`. Its `--help` lists the services it needs.

Atlas builds a small local image from `ICEBERG_REST_IMAGE`. The upstream fixture image has the Iceberg JDBC catalog but not the PostgreSQL JDBC driver that Supabase persistence needs. `ICEBERG_REST_POSTGRES_JDBC_VERSION` pins that driver. The build verifies the jar against `ICEBERG_REST_POSTGRES_JDBC_SHA512`, so change both values together.

## 5. Capabilities & limitations

<a id="7-capabilities-limitations"></a>
<a id="7-capabilities--limitations"></a>

Support tier: **experimental** — Capability contract declared; no cited cold-start, workflow, or upgrade qualification run yet (evidence at `v0.1.0`).

| Capability | Status | Verification | Notes |
|---|---|---|---|
| Persistent Iceberg REST catalog | supported | tested | Atlas layers the PostgreSQL JDBC driver into the catalog image and persists catalog metadata in Supabase with warehouse objects in MinIO. |
| Advanced Iceberg table operations | partial | untested | Atlas provides opt-in smoke scripts for merge, time travel, branching, evolution, streaming, and maintenance, but CI does not execute those operations against a live catalog. |
| External catalog and warehouse sources | not-supported | documented | The stock manifest supports only the in-stack container and requires Atlas Supabase plus MinIO rather than selectable external catalog or object-store modes. |
| Authenticated Iceberg REST API access | not-supported | documented | The Compose-network API has no Atlas authentication, and Atlas does not publish it on the host. A Compose overlay can publish ICEBERG_REST_PORT; the published catalog accepts cross-site writes. |

## 6. Troubleshooting

- `docker exec <PROJECT_NAME>-iceberg-rest curl -fsS http://localhost:8181/v1/config` returns the catalog configuration when the service is healthy. From another container, use `http://iceberg-rest:8181/v1/config`.
- If metadata disappears after restart, verify `CATALOG_URI` points at `jdbc:postgresql://supabase-db:5432/iceberg` and not the fixture image's SQLite default.
- If object writes fail, verify the `iceberg` MinIO service account exists and has access to the configured lakehouse buckets.

## 7. Dependencies & Integrations

<a id="5-dependencies-integrations"></a>
<a id="5-dependencies--integrations"></a>

### 7.1. Current — Upstream (this service calls)

<a id="51-current-upstream-this-service-calls"></a>
<a id="51-current--upstream-this-service-calls"></a>

| Service | Category |
|---|---|
| minio | data |
| supabase | data |

### 7.2. Current — Downstream (services that call this)

<a id="52-current-downstream-services-that-call-this"></a>
<a id="52-current--downstream-services-that-call-this"></a>

| Service | Category |
|---|---|
| spark | data |
| trino | data |
| airflow | agents |
| jupyterhub | apps |
| zeppelin | apps |

### 7.3. Architecture diagram

<a id="53-architecture-diagram"></a>

![iceberg-rest architecture](./architecture.svg)

[Open the full-size diagram](./architecture.html) for a full-screen view.

### 7.4. Future — Missing pair integrations

<a id="54-future-missing-pair-integrations"></a>
<a id="54-future--missing-pair-integrations"></a>

_No high-confidence opportunities identified._

### 7.5. Future — Candidate new services

<a id="55-future-candidate-new-services"></a>
<a id="55-future--candidate-new-services"></a>

_No high-confidence opportunities identified._

### 7.6. Future — Unused features in this service

<a id="56-future-unused-features-in-this-service"></a>
<a id="56-future--unused-features-in-this-service"></a>

_No high-confidence opportunities identified._
