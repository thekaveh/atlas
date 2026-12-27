# External Dependency Contract Ledger

Durable ledger for maintenance checks against consumed external contracts, as
required by the overnight maintenance spec's external-dependency contract
section. Each row records what was checked, the pinned or configured version,
the current/latest status observed during the pass, and the evidence source.

## 1. 2026-07-02 Maintenance Pass

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| Docker Compose `include:` support | Minimum v2.20.3, recommended v2.26.0 | Existing `DockerManager.check_compose_version()` parses `docker compose version --short` | Compose version floor is now enforced during startup preflight before the modular `include:` compose file is used | Guarded by `bootstrapper/tests/test_start_dependency_preflight.py`. The floor was raised to v2.23.1 on 2026-11-01 ([section 11](#11-2026-11-01-maintenance-pass)). |
| scikit-learn requirement in backend | `scikit-learn>=1.9.0` | PyPI reports 1.9.0 as the latest release, released 2026-06-02 | Requirement is valid for the Python 3.12 backend image, but host Python 3.10 cannot collect it | Do not lower the requirement for host-tool compatibility; run audits with the target Python version |
| JupyterHub Python requirements | `torch==2.4.1`, `nltk` unpinned | `pip-audit 2.10.1` under host Python 3.10 collected the requirements and reported 22 known vulnerabilities across `torch 2.4.1` and `nltk 3.9.4` | Vulnerability status only; no automatic upgrade attempted because PyTorch/PyG wheels are image-coupled | Resolved 2026-07-14 by the coordinated PyTorch 2.11/PyG migration and NLTK 3.10 floor documented below |
| MinIO client service-account commands | `pgsty/mc:RELEASE.2026-12-16T00-00-00Z` (Silo client; was `minio/mc:RELEASE.2025-08-13T08-35-41Z`) | MinIO current docs center `mc admin accesskey`; legacy `mc admin user svcacct` remains a replacement-bound contract to verify before future client bumps | `services/minio/init/scripts/init-minio.sh` still uses `mc admin user svcacct` create/edit/list | Validated end to end on 2026-09-28 against the pinned Silo server (see "MinIO client provisioning"); `svcacct` stays the contract until a deliberate move to `mc admin accesskey` or to another server (#1277) |
| n8n community package load path | `n8nio/n8n:2.48.7` | Self-hosted n8n loads manually installed community packages from `/home/node/.n8n/nodes/node_modules`; the image ships Node 24 and `n8n-workflow` 2.48.3 | Atlas runs the same pinned n8n image as a pre-start init, installs a committed npm lock with scripts disabled into the shared user folder, and blocks n8n startup on failure; custom specs must be exact versions | Guarded by `bootstrapper/tests/test_shell_script_contracts.py`, Compose byte-equivalence, and live pinned-image startup validation |

## 2. 2026-07-14 Maintenance Pass

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| JupyterHub Python/PyG stack | Superseded PyTorch 2.11 / PyG 0.6 family | Official CPU and PyG wheel indexes resolved for Linux/Python 3.11 | Core pair, PyG wheel index, and extension set move together | Superseded 2026-08-02 by the Torch 2.13 / PyG 0.8 family below |
| Ray server/client protocol | Server images `2.56.0`; clients `>=2.56.0,<2.57` | Multi-architecture CPU/GPU image manifests available | Compose defaults, service manifest, generated env, Backend, and Jupyter clients share one minor line | Fragment, Ray configuration, env assembler, and security-floor tests pass |
| Airflow core/providers | Core image `3.4.1`; the lock follows its constraints outside the Spark family | Airflow 3.4.1 (PyPI, 2026-12-11) is the newest release and publishes amd64/arm64 images. CVE-2026-107474 affects releases before 3.4.0. | Official constraints install core in the base image; the overlay install must not downgrade it | Linux/Python 3.13 locks match on both architectures with Spark 4.1.2. See [the 3.4.1 move](#50-2026-12-23-airflow-341-advisory-wave-and-comfyui-apt-pins-2194-1948-2108) and [the earlier provider-graph evidence](#21-airflow-provider-graph-evidence). |
| Parakeet GPU model stack | NeMo `>=3.0.0,<4.0`, ONNX `>=1.22`, Protobuf `>=5.29.6,<5.30`, Transformers `4.57.x` | NeMo 2.7.x still requires Transformers below 4.58 | Patched NeMo/model-file/protobuf floors resolve; remaining Transformers advisories require an operator-selected malicious model artifact | Request payloads cannot select `PARAKEET_MODEL`; compatibility exception is documented in requirements and `SECURITY.md` |
| Python package security floors | Click 8.4.2, Pillow 12.3.0, Requests 2.34.2, python-multipart 0.0.31/0.0.32 | OSV/PyPI audit run against every shipped requirements surface and both committed uv lockfiles | Patchable findings are upgraded; residual findings are classified by concrete code path and platform | Bootstrapper audit is clean; service exceptions are recorded in `SECURITY.md` and guarded by focused tests |
| DiskCache transitive advisory | `diskcache==5.6.3` via Ragas and Instructor | CVE-2025-69872 / GHSA-w8v5-vhqr-4h9v has no patched release as of 2026-07-14 | Backend Ragas code imports no disk-cache adapter and creates no attacker-writable cache directory; the vulnerable deserialization path is unreachable | Retain only as a documented exception; `test_ragas_advisory_surface_remains_unreachable` guards the code-path assumption |
| vLLM Metal managed host installer | Plugin `0.3.0.dev20260713103604`; core `0.24.0` | Latest signed GitHub release on 2026-07-13; upstream installer builds vLLM core 0.24.0 then installs the release wheel | Atlas now mirrors the upstream two-stage install using checksum-pinned release assets and verifies the API server import before recording success | Manager unit tests guard exact URLs, hashes, stale-environment reconciliation, and complete process-group shutdown |
| Docker Compose modular `include` floor | `>=2.20.3` | Docker's Compose file reference identifies 2.20.3 as the first release supporting top-level `include` | Startup must reject 2.20.0–2.20.2 before loading Atlas' modular Compose graph | Superseded 2026-11-01 by the 2.23.1 inline `configs.content` floor ([section 11](#11-2026-11-01-maintenance-pass)); `DockerManager`, preflight tests and operator docs now use 2.23.1 |
| Docling PDF pipeline controls | `docling==2.102.1` | The pinned API exposes `PdfPipelineOptions`, `TableFormerMode`, `AcceleratorDevice`, OCR full-page control, and formula/code enrichment | Atlas request and environment controls map to those exact pipeline fields; unsupported output formats fail validation | Pure contract tests cover every mapping without downloading models; provider tests guard stable public errors |
| Parakeet MLX aligned transcription | `parakeet-mlx==0.5.2` | The pinned result contract exposes `AlignedResult.sentences` with nested timestamped tokens | Segment and word responses serialize sentences and tokens rather than nonexistent top-level `segments`/`words` attributes | Focused fixture tests cover object and mapping results, absent timestamps, and request-flag semantics |
| Cloudflare Tunnel origin routing | `cloudflare/cloudflared:2026.6.1` | Cloudflare ingress rules support `httpHostHeader` to override the Host header sent to an origin | Each public hostname targets Kong and must override Host to the exact Atlas route alias, with Cloudflare Access in front | Service and security guides state the dual-layer requirement; a docs regression rejects omission |
| Local Deep Researcher runtime graph | Upstream commit `38f769f…`; generated hash-pinned lock | A fresh `pip-audit` found fixable Click, langchain-classic, LangSmith, and Soup Sieve advisories in the prior graph | Refresh adds explicit security floors while retaining the verified upstream lock and exact CLI/build pins | Regenerated locks resolve Click 8.4.2, langchain-classic 1.0.8, LangSmith 0.10.4, and Soup Sieve 2.8.4; `pip-audit` reports no known vulnerabilities |
| LightRAG document ingestion | Image `ghcr.io/hkuds/lightrag:v1.5.4` | Tagged `v1.5.4` routing and document APIs inspected on 2026-07-14; the track, list and delete routes on 2026-12-25 (#1366) | `/documents/text` canonicalizes `file_source` to a basename and returns `409` for an existing source. It returns a `track_id` before the document record exists. Identical text under another name becomes a failed `dup-` record that names the original. `DELETE /documents/delete_document` runs in the background, answers `busy` while any document is processed, and rebuilds shared entities from the cached extraction results | Backend emits a deterministic path-and-content hash basename and treats only `409` as idempotent replay success; focused adapter tests cover stability, path uniqueness, and replay. Deletes keep the LLM cache and are confirmed by `track_status` |
| Celery task retry envelope | `celery[redis]>=5.6.2,<5.7`; verified with 5.6.3 | Celery 5.6 task retry semantics inspected on 2026-07-14 | Replacement kwargs must clear original positional args; lease contention and transient recovery require independent counters; commit-ambiguous work/result claims must preserve ownership | RAG retries pass `args=()` with a complete kwargs envelope and retain the transient counter across lease-loss retries. Memory dispatch is kwargs-only; retries preserve a bounded transient counter and stable execution owner, while result-commit recovery resumes the Redis completion step without rerunning consolidation. |
| Weaviate object lifecycle | Image `cr.weaviate.io/semitechnologies/weaviate:1.38.17` | Official object CRUD and REST API inspected on 2026-07-15; the 2026-09-03 move from 1.38.2 to 1.38.13 and the 2026-10-01 move to 1.38.17 (#1286) are security patches inside the same minor line and do not alter the reviewed REST surface; the 1.38.17 move was smoke-tested against schema creation, object write and read, vector search and the gRPC port | Collection-qualified `HEAD /v1/objects/{class}/{id}` checks existence; `PUT` replaces an object; `PATCH` partially updates properties; GraphQL object queries expose `_additional.id`; `422` is not exclusively a duplicate signal | RAG ingestion replaces confirmed objects and reconciles stale profile IDs. Memory UUIDs provide deterministic IDs, while a durable Postgres marker reconciles desired active state and all legacy `pgFactId` matches; GraphQL `errors` prevent intent clearance. Focused tests cover validation, replay, shrink/removal, fallback, public state changes, races, supersession, and retention |

### 2.1. Airflow provider-graph evidence

The Linux/Python 3.13 provider graph resolves byte-identically for amd64 and arm64 with Spark 4.1.2.

The 2026-09-27 move to 3.3.2 recompiled the lock against itself. Only `apache-airflow`, `apache-airflow-core`, `apache-airflow-task-sdk`, `boto3` and `botocore` were released.

The overlay's `botocore` cap follows the base. The 3.3.2 image ships `aiobotocore` 3.9.1 (`botocore>=1.43.66,<1.43.76`) with `boto3`/`botocore` 1.43.75. The cap therefore moved from `<1.43.57` to `<1.43.76`, and the lock pins 1.43.75.

A pins-only bump retaining `botocore` 1.43.56 would have failed the Dockerfile's `pip check`.

Without Docker, `pip check` was reproduced from PyPI metadata over the base set. That set used `apache-airflow[<image extras>]==3.3.2` under `constraints-3.3.2`, overlaid with the lock. It reported zero problems on amd64 and arm64, matching the method's result for the shipped 3.3.1 pair.

The final image's real `pip check` and vulnerability gate run in CI's final-image job. A live bring-up on 3.3.2 passed on 2026-11-08; see [initialization evidence](#43-airflow-initialization-evidence) (#1276).

On 2026-10-28 the overlay also began upgrading the base's Snowflake connector. The 3.3.2 constraints ship `snowflake-connector-python` 4.7.3, which requires `filelock<4,>=3.5`.

The overlay now requires Snowflake 4.8.1 (`<5`), which accepts `filelock<5,>=3.12`. Its former `filelock<4` cap therefore became `filelock>=4.2.1,<5`. The lock pins Snowflake 4.8.1 and filelock 4.2.1.

virtualenv 21.14.10 requires `filelock>=3.24.2,<5`. Snowflake provider 6.17.0 requires connector 3.17.0 or later. `test_airflow_snowflake_repair_retains_reviewed_base_compatibility` guards these ranges.

The overlay also moves OpenTelemetry to 1.45.1 and its beta packages to 0.66b1. The base constraints ship `opentelemetry-exporter-prometheus` 0.65b0, which rejects that family. The overlay therefore pins exporter 0.66b1.

These ranges come from PyPI metadata and the `constraints-3.3.2` file, rechecked on 2026-10-29. On 2026-11-08 a no-cache build's `pip check` printed "No broken requirements found", and a live bring-up passed (#1276).

## 3. 2026-08-02 Maintenance Pass

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| JupyterHub Python/PyG stack | PyTorch `2.13.0`, torchvision `0.28.0`, torch-geometric `2.7.0` | torch-geometric ships a pure-Python `py3-none-any` wheel on PyPI and runs on its native fallbacks; the compiled accelerators are unavailable, as `pyg_lib` was published only at `data.pyg.org` — unresolvable since 2026-09-02, its CNAME target carrying no A record — and no scatter/sparse/cluster wheels were built for 2.13 | Torch, torchvision, and the compiled constraints move as one family; the image depends on no third-party wheel index, and unused torchaudio plus every unavailable extension are absent | The Linux/Python 3.13 graph resolves on both audited architectures, its Docker install is CPU-first, and lock/security-floor tests guard the family |
| Docling GPU Torch stack | `pytorch/pytorch:2.13.0-cuda12.6-cudnn9-runtime` at digest `sha256:6acf…f64b4`; Torch `2.13.0`, torchvision `0.28.0` | Official image manifest and matching Python pair resolved on 2026-08-02 | Base image and installed Torch pair must share the same release | Digest pin, provider contract test, and generated env parity guard all surfaces |
| Compiled service runtime graphs | Twelve committed runtime constraints: Backend, Airflow, JupyterHub, Parakeet GPU, Parakeet MLX, bootstrapper fallback, asset-baker, asset-worker, Docling GPU, Docling LightRAG adapter, MCP runtime, and the shared Open WebUI/LiteLLM init closure | Constraint-anchored compilation reproduces every closure for its target Python/platform, including Apple Silicon for Parakeet MLX and arm64 Linux for JupyterHub, asset-worker, and MCP; the shared init closure exactly owns both init Dockerfiles' pinned installs | Ranged direct manifests remain contributor-friendly while runtime installs use exact transitive constraints; the `.txt` suffix keeps transitive pins visible to Dependabot | `scripts.check_runtime_locks` is part of the required audit job and fails on input/lock closure drift |
| Runtime vulnerability audit | `pip-audit==2.10.0` over committed runtime/test constraints and both committed uv projects; `npm audit` over the asset-worker and n8n locks | PyPI and npm advisory results checked on 2026-08-25 | New advisories, registry errors, malformed audit responses, and stale exception entries fail CI; every discovered dependency manifest must appear in the audited inventory | Exceptions are exact and reachability-reviewed; Parakeet MLX retains only two advisories whose fixed wheel is unavailable for its resolved Apple Silicon graph. All other findings either fail the audit or carry their existing code-adjacent review rationale and deadline. The npm findings follow the same contract through `NPM_PROJECT_EXCEPTIONS`, which is empty since the n8n Zod entry retired on 2026-12-23. The former asset-worker GHSA-vfj7-8cjw-p6xm (braces 3.0.3) entry was retired after GitHub withdrew the advisory on 2026-10-23. Two capped advisories carry time-boxed exceptions; see [Reviewed Deferrals](#5-reviewed-deferrals). |
| cAdvisor isolation boundary | cAdvisor `v0.55.1` | Upstream documents raw-cgroup collection independently from Docker-only discovery and exposes a configurable `--docker` endpoint | Atlas points Docker discovery at a nonexistent socket, disables stored container labels, and mounts only `/sys`; no Docker socket/API proxy, host root, Docker data directory, or disk-device tree is exposed. The container is read-only with all capabilities dropped and `no-new-privileges` | Live smoke proof served cgroup CPU metrics with the restricted mount set; series use cgroup IDs instead of Docker names by design. Contract: [cAdvisor runtime options](https://github.com/google/cadvisor/blob/v0.55.1/docs/runtime_options.md) |
| Channel-tagged container defaults | Chatterbox GPU, TEI arm64, Jenkins LTS JDK 21, Node 22 bookworm-slim | Registry multi-platform indexes inspected on 2026-08-02 | Human-readable channel tags remain operator-overridable, but checked-in defaults bind the inspected immutable index digest | Manifest/Compose/Dockerfile pin tests reject regression to bare channel tags |
| Dependabot deleted-path alerts | 38 alerts for historical `tts-provider/localhost/uv.lock` | Path absent from every live branch; history retained in Git | Deleted manifests must not remain actionable security inventory | All 38 dismissed as `not_used`; active-path alerts remained open for remediation or explicit reachability triage |
| LightRAG async Docling parser | Image `ghcr.io/hkuds/lightrag:v1.5.4`, tag commit `9a45b64c` | Pinned client source and image contract inspected on 2026-08-03 | Client submits multipart field `files` to `POST /v1/convert/file/async`, polls `GET /v1/status/poll/{task_id}`, downloads `GET /v1/result/{task_id}`, and expects a ZIP result | The isolated adapter implements only this public route subset; executable contract tests assert methods, paths, field name, payloads, polling states, and cleanup |

## 4. 2026-08-03 Contract Closure

| Integration point | Exact version inspected | Consumed contract checked | Evidence / disposition |
|---|---:|---|---|
| MinIO client provisioning | `pgsty/mc:RELEASE.2026-12-16T00-00-00Z@sha256:6dbd022b…` (Silo client, commit `7b509c1`; was `RELEASE.2026-09-16`, see [§66](#66-2026-12-24-minio-client-release2026-12-16-1002); was `minio/mc:RELEASE.2025-08-13T08-35-41Z`, local image ID `sha256:5dee113e…63ad1`) | The pinned executable accepts `mc admin policy create TARGET POLICYNAME POLICYFILE`; `mc admin user svcacct add ALIAS ACCOUNT` with `--access-key`, `--secret-key`, and `--policy`; and `svcacct edit ALIAS SERVICE-ACCOUNT` with `--secret-key` and `--policy` | Pinned command help and Silo provisioning probes passed. See [dated client evidence](#41-minio-client-provisioning-evidence), including scoped access, the binary migration and remaining live checks. |
| MinIO-compatible server image | `pgsty/silo:RELEASE.2026-09-16T00-00-00Z@sha256:635197cb…` (Silo, commit `2a4d514`, Go 1.27.1; replaces `quay.io/minio/minio:RELEASE.2025-09-07T16-13-09Z`) | The compose command `server /data --console-address :9001` still works because the image entrypoint maps `server` to `silo server`; the `MINIO_*` environment, `/minio/health/live` (via the image's curl), `/minio/v2/metrics/cluster` with `MINIO_PROMETHEUS_AUTH_TYPE=public`, and the console on 9001 are preserved; the image runs as root like the one it replaces, so existing volumes need no ownership change | Health, metrics and console probes passed on 2026-09-28. See [dated server evidence](#42-minio-server-evidence) for migration context, the false-positive review and unresolved upgrade checks. |
| n8n workflow/package lifecycle | `n8nio/n8n:2.48.7` (2.28.2 CLI paths in the 2026-08-03 row; 2.48.7 re-executed in section 22) | `import:workflow` accepts `--input` and `--activeState=fromJson`; `publish:workflow` accepts `--id`. Community packages are installed with committed `npm ci --omit=dev --ignore-scripts`; Atlas does not consume an n8n package-management REST endpoint. | Executed both pinned-image CLI help paths on 2026-08-03. Existing executable workflow/import tests and the committed npm lock guard the remaining contract. |
| Airflow initialization | `apache/airflow:3.4.1`, local image ID `sha256:46739ba4…d441e` (linux/arm64) | `airflow db migrate`. The admin user is created and re-synced by `services/airflow/init/scripts/airflow_admin.py`, which calls the FAB provider's `user_command.users_create` and `user_reset_password` in-process, so no password is on argv. Connections are imported by `airflow_connection.py` with `airflow connections delete` and `airflow connections import --overwrite <file>`. | Re-verified on 2026-12-23 on 3.4.1, including a 3.3.2 database upgrade (§50). On 2026-11-12, against a live `data-eng` stack: the admin row carries the `.env` password with the Admin role, the connections store the `.env` values, and `example_etl_with_llm` reached the landing bucket through `minio_default`. The 2026-11-08 `users create` and `connections add` evidence below describes the old init and is kept for history. See [initialization evidence](#43-airflow-initialization-evidence) (#1276, #1381). |
| Alpine init-image base | `alpine:3.24.4@sha256:f59abe65…c71bf` (index digest; `musl` 1.2.6-r3, `zlib` 1.3.2-r1) | Every exact `apk add` pin in the init images resolves in this base: `ca-certificates` 20261020-r0, `curl` 8.23.0-r0, `python3` 3.14.11-r0 (repinned 2026-12-23), `jq` 1.8.2-r0, `bash` 5.3.9-r1, `openssl` 3.5.10-r0 (backup init takes `>=3.5.9-r1`), `gettext` 1.0-r0, `wget` 1.25.0-r3 | On 2026-11-09 the comfyui-init, hermes-init, lightrag-init, ollama-pull, openclaw-init, label-studio-init, langfuse-init and mlflow-init images built on it. Pinned Trivy 0.74.0 reported no HIGH or CRITICAL OS finding in any of them, including CVE-2026-107891 (`musl`) and CVE-2026-85091 (`zlib`) from 3.24.2 (#1962). Since 2026-12-23 the eight Dockerfiles run `apk upgrade` first, because busybox and OpenSSL updates came out after this base. The eight images then report no fixable HIGH or CRITICAL finding (linux/arm64). |
| Docker Compose orchestration | Docker Compose `5.1.4`; Atlas minimum `2.23.1` (was `2.20.3` until 2026-11-01) | Top-level `include`, `--env-file`, `config -q`, JSON config/ps output, explicit service targets, and project-name placement | The local exact binary passed the full Compose configuration/source-permutation suite; startup separately enforces the documented minimum before using modular includes. |
| Local Deep Researcher aiohttp floor | `aiohttp>=3.14.3` in the combined lock inputs; resolved `3.14.3` | CVE-2026-59881 and CVE-2026-69243 are fixed in 3.14.2; CVE-2026-69244 is fixed in 3.14.3 | The lock refresher now applies the patched floor over the manifest-pinned upstream graph; byte-equivalence and the repository-wide vulnerability audit guard it. |

### 4.1. MinIO client provisioning evidence

Each pinned-image `--help` path was executed on 2026-08-03. These match the commands and flags in `services/minio/init/scripts/init-minio.sh`; the previous migration deferral is closed.

On 2026-09-28, `quay.io/minio` had stopped serving anonymous pulls. The `mc` binary from the pinned `pgsty/mc` image ran the unmodified `init-minio.sh` twice against the pinned Silo server. The first run created 16 buckets and 13 scoped service accounts. The second edited all 13 accounts.

boto3 probes confirmed read-write, read-only and no-access scoping, multipart upload and presigned GET. A scoped key's attempt to create a service account was denied, covering the CVE-2025-62506 escalation. The live stack checks passed on 2026-11-08 (#1278).

On 2026-10-03 (#1288), `services/jenkins` and `services/backup` moved onto this same digest-pinned image. They left the abandoned official `minio/mc` release `RELEASE.2025-08-13T08-35-41Z` (Go 1.24.6, 43 HIGH/CRITICAL scanner rows).

Both Dockerfiles use `COPY --from` to copy statically linked `/usr/bin/mc` to `/usr/local/bin/mc`. The binary reports `mc version RELEASE.2026-09-16T00-00-00Z` and Go 1.27.1. SHA-256 values re-extracted from the index that day are `1e745aaf…86b8` on amd64 and `d89a6daf…48fa` on arm64.

The backup entrypoint checks the committed checksums and version at every start. It fails closed instead of downloading. A Trivy 0.74.0 scan of that binary on both platforms reports no HIGH/CRITICAL finding.

### 4.2. MinIO server evidence

MinIO stopped publishing community images in October 2025 and deleted `minio/minio` from Docker Hub on 2026-09-11. Since 2026-09-24, `quay.io/minio` has returned 401 to anonymous pulls. Silo was adopted as an actively released AGPL fork with dated multi-arch tags.

On 2026-09-28, probes used the binary extracted from the pinned amd64 image. Health, metrics and console each returned 200.

The CVE-2026-39414 fix is present in source: `internal/s3select/csv/reader.go` bounds each record at 1 MiB. Trivy's pseudo-version match is therefore excepted as a false positive.

On 2026-11-08 Silo started on a volume written by `RELEASE.2025-09-07`, and the seeded object and service account survived. After S3 traffic the Grafana panels `minio_s3_requests_total` and `minio_cluster_usage_total_bytes` populated. A fresh bring-up, the S3A and lakehouse smokes, and a local-mode backup and restore also passed (#1278). The long-term server choice remains tracked in #1277.

### 4.3. Airflow initialization evidence

All three pinned-image CLI help paths were re-executed against `3.3.1` on 2026-08-22. These were `db migrate`, `users create` with all six flags, and `connections add` with all eight typed flags. Init-script tests guard the exact flags and idempotent delete/add sequence.

The 2026-09-27 move to `apache/airflow:3.3.2` was checked statically, without Docker. Its platform manifests were `linux/amd64@sha256:6f870ad5…` and `linux/arm64@sha256:0a56a5db…`.

A wheel diff of `apache-airflow-core` 3.3.1 against 3.3.2 leaves the relevant arguments in `cli/cli_config.py` unchanged. Those arguments belong to `db migrate` and `connections add`. The `users create` command comes from `apache-airflow-providers-fab==3.7.3`, which the lock keeps.

The `connections add` command now prints success as a table with redacted extras instead of a URI. The init script does not parse that output.

On 2026-11-08 the help paths were re-executed against the pulled 3.3.2 image (#1276). It has local image ID `sha256:8f238ca7…3b494` on linux/arm64, and its index lists the same platform manifests as above. `db migrate`, `users create` with all six flags, and `connections add` with all eight typed flags are present.

On 2026-11-12 the init script changed (#1381): `airflow_admin.py` and `airflow_connection.py` replace the `users create` and `connections add` calls. A `data-eng` stack on this branch ran `airflow-init` cleanly. The admin row verified against the `.env` password, the Admin role was present, the stored connection values matched `.env`, and the example DAG's MinIO task succeeded.

The same day, a disposable stack built the Airflow image on that base without cache. Its `pip check` reported "No broken requirements found". `airflow-init` ran `db migrate`, created the admin user and seeded the five connections. A second run re-synced the admin password and re-added every connection, which `connections add` allows only after the delete. `/api/v2/monitor/health` returned 200 with healthy metadatabase, scheduler and DAG processor. `lakehouse_spark_submit_smoke` and `example_etl_with_llm` both completed with state `success`.

## 5. Reviewed Deferrals

| Gap | Interim controls | Owner | Review trigger / deadline |
|---|---|---|---|
| Four final-image builds outside the hosted scanner profile | Manifest bases and remote Dockerfile/base-index drift are checked; excluded final contents are not fully scanned. See [residual coverage](#51-final-image-exclusion-coverage). | Atlas maintainers | Resolve or renew the residual final-image gap with evidence by 2027-02-12 (renewed 2026-11-14 for 90 days from 2026-11-30, owner-approved; earlier renewed from 2026-09-15 with both rationales re-verified; the `expired_at` dates in `.container-scan-exclusions.yml` and CHANGELOG.md record it); re-open immediately if any excluded build becomes a published Atlas artifact. |
| Parakeet GPU fsspec and Hydra advisories under time-boxed exceptions | `services/parakeet/provider/gpu/requirements-locked.txt` keeps fsspec 2024.12.0 (PYSEC-2026-4217 / GHSA-27vj-qcqg-25rc, fixed in 2026.6.0). It also keeps hydra-core 1.3.2 (PYSEC-2026-4221 / GHSA-c3wx-c55w-pxjq, fixed in 1.3.6). NeMo 3.0.0 admits only `hydra-core>1.3,<=1.3.2` and `lightning>2.2.1,<=2.4.0`. Lightning 2.4.0 requires `fsspec[http]<2026.0`. Atlas restores only the operator-selected `PARAKEET_MODEL`; this is not a reachability review. The owner approved time-boxed exceptions for both IDs on 2026-10-29, in `scripts/audit_runtime_locks.py`. | Atlas maintainers | Re-review by 2027-02-09 (renewed 2026-11-12 for 90 days), and at each NeMo release; 3.0.0 was the newest on 2026-10-29. Remove the exceptions on an upstream cap lift. |
| n8n community-node Zod advisory (exception retired 2026-12-23) | `services/n8n/init/config` resolved zod 3.25.76 (GHSA-mrhx-c7xc-m3w5, fixed in 4.6.6) under a time-boxed exception, approved on 2026-10-29. `n8n-workflow` 2.50.13 resolves zod 4.6.7, so `npm audit` reports nothing and the entry is gone. | Atlas maintainers | None. A new npm advisory needs a new review. |
| CPython 3.10 end of life in shipped Spark, Ray and Zeppelin runtimes | PEP 619 ended Python 3.10 security support in October 2026. Ray moves to `rayproject/ray:2.56.0-py313` and `-py313-gpu` under #1374. Spark `apache/spark:4.1.2` runs the Ubuntu 22.04 (jammy) `python3` package (Python 3.10). All `apache/spark-docker` Dockerfiles for 4.1.2, 4.1.4, 4.2.1 and 4.3.0 build on `eclipse-temurin:*-jammy` (checked 2026-12-04), so no official tag has a newer Python. Both Zeppelin `build/pyspark-env/` locks pin `python-3.10.21` to match the Spark executors. Ubuntu 22.04 standard security maintenance ends 2027-06-01 (endoflife.date, 2026-12-04). The `apache/zeppelin:0.12.1` base also carries Ubuntu 20.04 and conda Python 3.7 and 3.9 envs. | Atlas maintainers; decision 2026-12-04: Ray follows #1374, Spark and Zeppelin wait for a trigger | Review by 2027-04-30. Triggers: (1) an `apache/spark` Dockerfile builds on a non-jammy base or a Python 3.11+ image; (2) the Spark family move in #996 is prepared; (3) Ubuntu 22.04 standard maintenance end on 2027-06-01 draws near. Exit: move Spark to a Python 3.11+ image, then re-solve both Zeppelin `pyspark` locks and run a `%spark` paragraph. Tracked in #2313. |

### 5.1. Final-image exclusion coverage

The two CUDA final builds still have their exact manifest base images scanned.

For the two remote LLM Graph Builder contexts, the nightly watch fetches the commit-pinned Dockerfiles. It compares every literal base-image index digest with the reviewed baseline in `.container-scan-exclusions.yml`.

This detects upstream Dockerfile/base-index drift but does not build or vulnerability-scan the excluded final images. With unchanged bases, it does not cover apt, pip, yarn or downloaded model contents.

The exclusion ledger is machine-checked against the complete Compose build inventory. It requires substantive reasons and expires every exclusion.

## 6. 2026-08-05 Maintenance Pass

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| TEI reranker amd64 + GPU image pins | `ghcr.io/huggingface/text-embeddings-inference:cpu-1.9@sha256:ad950d30…ea07` (amd64 CPU) and `…:1.9@sha256:536efce2…df91` (GPU) | Single-platform `linux/amd64` indexes resolved via `docker buildx imagetools inspect` on 2026-08-05; the `cpu-1.9` family tag and bare `1.9` minor tag are republished per patch | Checked-in defaults bind the immutable index digest so two pulls days apart resolve to identical content; mirrors the existing arm64 `cpu-arm64-latest@sha256:35c50…` pin | Pinned in `services/tei-reranker/service.yml`, `service_config.py` fallbacks, and the compose inline fallback; `.env.example` regenerated; the channel-tag pin test now covers both TEI architectures and the fragment-equivalence baseline normalizes the pinned forms |
| Jenkins compose build-arg fallback | `jenkins/jenkins:lts-jdk21@sha256:c1e4c349…16d0` (Jenkins 2.568.3; re-resolved from the `lts-jdk21` channel on 2026-09-17, previously `f4f65e6c…d1d02` = 2.568.1) | Effective default was already digest-pinned via the Dockerfile ARG, service.yml, and `.env.example`; only the compose inline `${JENKINS_IMAGE:-…}` fallback still read the bare LTS channel tag | An operator running `docker compose up` without the bootstrapper-generated `.env` previously resolved the bare moving tag; the fallback now matches the pinned effective default | Mirrored into `services/jenkins/compose.yml`; rendered config unchanged because `JENKINS_IMAGE` is always supplied |
| Parakeet startup supervised restart | `services/parakeet/provider/startup.py` `ModelStartup` | Reviewed 2026-08-05 against the documented "fatal timeouts return 504 before the provider process exits for supervised restart" contract | The generic-exception branch previously left the container alive returning 503 on transient loader failures; it now mirrors the deadline branch and terminates for supervised restart | Pinned by `test_startup_loader_failure_is_generic_unhealthy_and_terminates`; see the [CHANGELOG](../CHANGELOG.md) entry "Fixed — 2026-08-05 — Provider startup, bounded-subprocess, and supply-chain hardening" |
| Bounded-subprocess parent-loss + deadline | `bootstrapper/core/process_runner.py` | Reviewed 2026-08-05; the reaper now bounds its post-SIGKILL wait and the cleanup contextmanager intercepts SIGHUP | A D-state leader can no longer wedge the deadline path, and `start_new_session=True` children are reaped on terminal close / SSH disconnect | Full `test_process_runner.py` + `test_bounded_subprocess.py` (153 tests) pass; see the [CHANGELOG](../CHANGELOG.md) entry "Fixed — 2026-08-05 — Provider startup, bounded-subprocess, and supply-chain hardening" |

## 7. 2026-08-25 Maintenance Pass

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| asyncpg pool lifecycle | Backend lock's `asyncpg==0.31.0` | Public pool methods inspected on 2026-08-25 | Pool reuse checks `Pool.is_closing()` rather than the private `_closed` field; readiness independently validates the same pool bounds before its dedicated probe; shutdown awaits `Pool.close()` with a finite deadline and calls `Pool.terminate()` if the deadline expires | Backend unit tests cover invalid size bounds, public pool state, readiness validation, graceful close, and forced termination of a stuck close |
| Ray job submission and cancellation | Backend runtime's `ray[client]==2.56.0` | Exact pinned SDK surface inspected on 2026-08-25 | `JobSubmissionClient.submit_job(submission_id=…)` provides the stable caller-owned ID; duplicate submissions surface `RuntimeError`; `get_job_info` reconciles ambiguous submission outcomes; and `stop_job` supplies cooperative cancellation | Backend contract tests pin caller-supplied submission IDs, duplicate reconciliation, status lookup, and cancellation without requiring a live Ray cluster |
| ComfyUI targeted job cancellation | Upstream core `v0.27.0` via `COMFYUI_MPS_REF` (managed MPS path only) | The pinned HTTP surface exposes `POST /api/jobs/{job_id}/cancel` with an exact `{\"cancelled\": bool}` response and records `execution_interrupted` in job history | Atlas must cancel by percent-encoded job id atomically, never infer ownership from a queue snapshot or fall back to bodyless global `/interrupt`; unsupported older localhost instances fail closed | Both ComfyUI adapters validate status, JSON shape, and the boolean type. Provider, compatibility-route, gateway-redelivery, identity, and interrupted-history tests run without a live stack. |
| Celery OpenTelemetry propagation | `opentelemetry-instrumentation-celery==0.65b0` | The exact backend runtime graph compiles for the target Linux/Python 3.12 environment | FastAPI and Celery workers share the configured OTLP endpoint, while each process owns its tracer provider; producer instrumentation shares the FastAPI provider inside the web process, and each worker process initializes its own instrumentation after fork | Backend tests verify producer instrumentation with the web provider, worker signal initialization, per-process service naming, and Compose environment forwarding; the exact runtime-lock gate prevents dependency drift |
| GitHub Actions cache action | `actions/cache@55cc8345863c7cc4c66a329aec7e433d2d1c52a9` (`v6.1.0`) | The v6.1.0 release tag was resolved to this commit through the GitHub API on 2026-09-16 (previously `v4` at `0057852b…`, resolved 2026-08-25); v5+ runs on the Node.js 24 runtime, which the hosted `ubuntu-24.04` runners provide | Workflow execution is bound to the reviewed commit rather than a mutable major tag | Repository tests scan every workflow action reference and reject mutable pins |
| GitHub repository security settings | Secret scanning, push protection, and Dependabot security updates enabled | Live repository settings re-read through the GitHub API on 2026-08-25 | New committed secrets are blocked and supported dependency advisories receive automated security-update PRs | Enabled all three controls. Five additional alerts whose only manifest path was the retired `tts-provider/localhost/uv.lock` were dismissed individually as `not_used`; 12 active-path alerts remain governed by the repository's exact, stale-checked reachability exceptions. |
| Container image vulnerability gate | Trivy `v0.74.0`; `aquasecurity/setup-trivy` pinned to commit `81e51434…f567` | Official release and immutable action commit resolved through the GitHub API on 2026-08-25 | Inputs are attempted on both declared scan platforms; failures remain visible. See [detailed evidence](#71-container-image-vulnerability-gate-evidence) for inventory counts, gating, exceptions and resource limits. | Inventory, source contracts and exclusions are executable. The [detailed evidence](#71-container-image-vulnerability-gate-evidence) names their owners and retains the distinction from registry discovery. |
| LLM Graph Builder remote base images | Upstream source commit `4a412f4688cf4096976045c019edc0a7f6ddcb6b`; `python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14`; `node:20@sha256:8f693eaa7e0a8e71560c9a82b55fd54c2ae920a2ba5d2cde28bac7d1c01c9ba5`; `nginx:alpine@sha256:25a0ee122bb000ec1286aa01f6dd34c8e01fb1a2c730e723398c513093cdc2c8` | The pinned Dockerfiles and all index moves were reviewed. See [dated base-image evidence](#72-llm-graph-builder-base-image-evidence) for content changes, unchanged platforms and the package-closure limitation. | The reviewed baseline must exactly equal the three literal bases discovered from the two pinned Dockerfiles; every check resolves their current multi-platform index digests and fails closed on added or removed bases. When an index digest moved, the check compares the reviewed `linux/amd64` and `linux/arm64` manifests and fails closed if either changed or is missing; a move that leaves both unchanged passes and names the new index (#2411). | `.container-scan-exclusions.yml` records only the reviewed registry indexes. `bootstrapper/tests/test_container_security.py` pins the reviewed fixture and ledger evidence, while `scripts.upstream_drift_watch` owns bounded live source and registry verification. |

### 7.1. Container image vulnerability gate evidence

The reviewed inventory contains:

- All 71 manifest-owned image defaults.
- 2 Dockerfile-only build inputs.
- 3 digest-qualified bases from commit-pinned remote build contexts.

Inputs are attempted on both `linux/amd64` and `linux/arm64` unless the manifest declares an explicit single architecture. This is currently producing 145 isolated image-platform scans. Scheduled scan failures expose unsupported registry variants instead of silently omitting them.

The required Build-validation job fetches and parses the pinned remote Dockerfiles, verifies their reviewed base digests, and scans those bases when remote inputs change. It builds no local Dockerfile. The Final-image scan job builds and scans every hosted-runner-supported local runtime image, then removes it. That job reports on every run but is not a required check (#1002).

Local final-image scans fail every fixable High/Critical finding. Vendor-unfixed findings remain visible in the scheduled complete scan and automatically fail the local-image scans when a fix appears.

A fixable finding may be deferred only by an exact package/path exception. The exception needs a substantive reason and a review horizon of at most 90 days.

The executable inventory, remote-source contract and reviewed final-build exclusions are provided by:

- `.github/workflows/container-security.yml` and `.github/workflows/services-lint.yml`.
- `.trivyignore.yaml` and `.container-scan-exclusions.yml`.
- `scripts.container_security` and `scripts.upstream_drift_watch`.

The former multi-architecture deferral is closed by explicit dual-platform attempts, not registry discovery. The scheduled matrix is capped at four concurrent jobs. The Final-image scan and the scheduled local-image scan reclaim each loaded image and its BuildKit cache before proceeding, bounding runner disk use.

### 7.2. LLM Graph Builder base-image evidence

The pinned column above retains the reviewed source commit and three base-image indexes. The following record preserves each dated review.

Since 2026-12-20 (#2411), an index move that leaves the reviewed `linux/amd64` and `linux/arm64` manifests unchanged no longer fails the check, so it needs no refresh or subsection. Seven of the eighteen reviews below (§7.2.4, §7.2.6, §7.2.8, §7.2.11, §7.2.14, §7.2.16 and §7.2.18) record moves of that kind.

#### 7.2.1. 2026-09-02 — Python index and Nginx content

Both commit-pinned upstream Dockerfiles were fetched from `neo4j-labs/llm-graph-builder`. Their literal `FROM` instructions were re-read on 2026-09-02 UTC.

Docker Hub index inspection initially found only the Python channel had moved. Its index identified Python `3.12.14-slim-trixie` from `docker-library/python@688a0b86bb44289df16a363e9f41d90514c1a5f9` on the hosted scan architectures. The reviewed platform manifests were:

- `linux/amd64@sha256:2fe5997d249a808b8eeea52c58a1dbffbba28754dc11699ef5c029f2d818ce79`.
- `linux/arm64/v8@sha256:3949e4271b0a3ff82afac7306764c313dcc8edeeb89c0376a3c2ac6007c66b1d`.

The Python index move re-published only attestation manifests. Both reviewed platform manifests re-resolved unchanged, so scanned image content was identical. The recorded index advanced from `sha256:e5c9fa26ffb76e11e0f054f30dc2523a2f9693f0c36c0cf1e39b27e152d899fc`.

Nginx moved the same day with genuinely new content: both platform manifests changed. A pinned Trivy scan of outgoing `sha256:db35bfc6...` reported four fixed HIGH findings:

- CVE-2026-14456 in libcrypto3/libssl3.
- CVE-2026-66046 and CVE-2026-76641 in libexpat.

Incoming `sha256:a9ae6f6d...`, on Alpine 3.24.1, reported none. The baseline advanced because the new image strictly reduced exposure.

Nginx re-published its index later that day, from `sha256:a9ae6f6d...` to `sha256:72ba65eb...`. Both platform manifests re-resolved unchanged. This second move was attestation-only and carried no new content to review.

#### 7.2.2. 2026-09-16 — Nginx update and attestation

The Nginx index moved from `sha256:72ba65eb...` to `sha256:17ad11d8...` with genuinely new content. Both platform manifests changed:

- `linux/amd64`: `sha256:bd43d3d8...` to `sha256:2aacff5f...`.
- `linux/arm64/v8`: `sha256:ac1c5b25...` to `sha256:7e311142...`.

This carried nginx 1.31.5 to 1.31.6 on the same Alpine 3.24.1. A pinned Trivy 0.74.0 scan of the outgoing amd64 manifest reported seven fixed HIGH findings in util-linux's `libuuid` 2.42.1-r0:

- CVE-2026-53612, CVE-2026-53613 and CVE-2026-53614.
- CVE-2026-76642, CVE-2026-78408, CVE-2026-78409 and CVE-2026-78410.

The incoming manifest reported none. The baseline advanced because the replacement strictly reduced exposure.

Later that day, Nginx re-published the index from `sha256:17ad11d8...` to `sha256:c8497b18...`. The reviewed `linux/amd64@sha256:2aacff5f...` and `linux/arm64/v8@sha256:7e311142...` manifests re-resolved unchanged. That move was attestation-only and carried no new content to review.

#### 7.2.3. 2026-09-17 and 2026-09-18 — Alpine point release

On 2026-09-17 UTC, the Nginx index moved from `sha256:c8497b18...` to `sha256:3a7edb15...` with genuinely new content:

- `linux/amd64`: `sha256:2aacff5f...` to `sha256:7396be67...`.
- `linux/arm64/v8`: `sha256:7e311142...` to `sha256:03cceb15...`.

The same nginx 1.31.6 moved from Alpine 3.24.1 to Alpine 3.24.2. Pinned Trivy 0.74.0 scans of outgoing and incoming amd64 manifests both reported zero fixed HIGH or CRITICAL findings. The baseline advanced on a point release that neither added nor removed exposure.

On 2026-09-18 UTC, the index moved from `sha256:3a7edb15...` to `sha256:62ff2089...`. The reviewed `linux/amd64@sha256:7396be67...` and `linux/arm64/v8@sha256:03cceb15...` manifests re-resolved unchanged. That move was attestation-only and carried no new content to review.

#### 7.2.4. 2026-09-19 — Python Debian update and repeated indexes

The Python index moved from `sha256:78387bc3...` to `sha256:23b5dc88...` with genuinely new content:

- `linux/amd64`: `sha256:2fe5997d...` to `sha256:44ff437bba879d4941b710a369a8f19266aea34b29002807f0c487fabc9eec9b`.
- `linux/arm64/v8`: `sha256:3949e427...` to `sha256:950206c37262dd86c55659797f6ee418fee30535072f65a82ed470d985f5cda5`.

The same Python 3.12.14 moved from Debian 13.6 to Debian 13.7. A pinned Trivy 0.74.0 scan of the outgoing amd64 manifest reported thirteen fixed HIGH findings:

- Seven in `perl-base` 5.40.1-6: CVE-2026-8376, CVE-2026-13221, CVE-2026-42496, CVE-2026-42497, CVE-2026-48962, CVE-2026-57432 and CVE-2026-57433.
- Three in `libpcre2-8-0` 10.46-1~deb13u1: CVE-2026-86145, CVE-2026-89157 and CVE-2026-89161.
- Two in `libsqlite3-0` 3.46.1-7+deb13u1: CVE-2026-11822 and CVE-2026-11824.
- One in `gzip` 1.13-1: CVE-2026-41992.

The incoming manifest reported none. The baseline advanced because the replacement strictly reduced exposure.

The index moved again that day, from `sha256:23b5dc88...` to `sha256:b699c2a5...`. Both reviewed platform manifests re-resolved unchanged, making that move attestation-only.

A third move, from `sha256:b699c2a5...` to `sha256:2f17fc04...`, again left both reviewed platform manifests unchanged. Three index moves in one day without content changes inform whether this baseline should pin indexes or platform manifests.

#### 7.2.5. 2026-09-23 — package-closure comparison and its limit

The Nginx index moved from `sha256:62ff2089...` to `sha256:1ed1b0e1...` with genuinely new content:

- `linux/amd64`: `sha256:7396be67...` to `sha256:0530961f...`.
- `linux/arm64/v8`: `sha256:03cceb15...` to `sha256:84dd96a0...`.

Seven of eight layer digests differed; image creation dates changed from 2026-09-17 to 2026-09-22. The usual pinned-Trivy comparison was unavailable because the vulnerability database was unreachable from this host. Both `mirror.gcr.io/aquasec/trivy-db:2` and `ghcr.io/aquasecurity/trivy-db:2` repeatedly returned `context deadline exceeded`.

The outgoing and incoming amd64 manifests were therefore compared by installed-package closure. Both reported Alpine `3.24.2`, nginx `1.31.6` and a **byte-identical** `apk info -v` inventory. The full package list had zero diff.

Trivy's Alpine OS-package analysis derives entirely from that installed-package set. Identical inventories therefore imply identical OS-package findings, despite the changed layers.

This proof substitutes package-closure equivalence for a CVE-count delta and does not cover non-package file content. Re-run the pinned scan at the next reviewed move when the database is reachable.

#### 7.2.6. 2026-09-27 — unscanned-architecture carry-forwards

Both channels moved without changing any scanned content:

- Python: `sha256:2f17fc04...` to `sha256:f77ac9e4...`.
- Nginx: `sha256:1ed1b0e1...` to `sha256:df221db8...`.

Each index rebuilt only `linux/riscv64` and its attestation manifest:

- Python: `sha256:89e07fe8...` to `sha256:a3294718...`, created 2026-09-25.
- Nginx: `sha256:6d10d98c...` on 1.31.5 to `sha256:bc775025...` on 1.31.6, created 2026-09-26.

The reviewed, scanned manifests re-resolved unchanged:

- Python: `linux/amd64@sha256:44ff437b...` and `linux/arm64/v8@sha256:950206c3...`.
- Nginx: `linux/amd64@sha256:0530961f...` and `linux/arm64/v8@sha256:84dd96a0...`.

Atlas neither builds nor scans `linux/riscv64`, so neither move carried new content to review. Both baselines advanced as carry-forwards. The pinned column had still shown the pre-2026-09-23 Nginx index `sha256:62ff2089...`; it was corrected to the current one.

#### 7.2.7. 2026-10-02 — Python security reduction and later index

The Python index moved from `sha256:f77ac9e4...` to `sha256:eeb8088e...` with genuinely new content:

- `linux/amd64`: `sha256:44ff437b...` to `sha256:6b1f85a08c199d29d5b6d71ab9c27bd5b3b393492e01216a15758ff69c4be8b8`.
- `linux/arm64/v8`: `sha256:950206c3...` to `sha256:18d23907c5d7ef2ca1b0ea8b4a73fe4a6ae47114c257a1afed8bc66c3886f8cb`.

Python 3.12.14 moved to `3.12.15-slim-trixie` from `docker-library/python@2a3b794c223ab067d122719541cdd54a068732a5`. The image stayed on Debian 13.7 and was created on 2026-10-01.

Pinned Trivy 0.74.0 scans used the database of 2026-10-01 19:00 UTC. The outgoing amd64 manifest reported seven fixed HIGH findings:

- CVE-2026-75804 and CVE-2026-84782 in OpenSSL 3.5.7-1~deb13u2 (`libssl3t64`, `openssl`, `openssl-provider-legacy`).
- CVE-2026-103111 in `libpcre2-8-0` 10.46-1~deb13u2.

The incoming manifest used OpenSSL 3.5.7-1~deb13u3. It retained only CVE-2026-103111 in unchanged `libpcre2-8-0`. The baseline advanced because the replacement strictly reduced exposure.

Later that day, the index moved from `sha256:eeb8088e...` to `sha256:dddfd7e0...` without changing scanned content. Only `linux/ppc64le` and its attestation manifest were rebuilt: `sha256:32e353a2...` on 3.12.14 became `sha256:5ff0e967...` on 3.12.15, created 2026-10-02.

The reviewed `linux/amd64@sha256:6b1f85a0...` and `linux/arm64/v8@sha256:18d23907...` manifests re-resolved unchanged. Atlas neither builds nor scans `linux/ppc64le`, so the baseline advanced as a carry-forward.

#### 7.2.8. 2026-10-04 — riscv64-only index

The Python index moved from `sha256:dddfd7e0...` to `sha256:02108f5d...` without changing scanned content. Only `linux/riscv64` and its attestation manifest were rebuilt. Its manifest changed from `sha256:a3294718...` to `sha256:7fc49aec...` on 3.12.15, created 2026-10-04.

The reviewed `linux/amd64@sha256:6b1f85a0...` and `linux/arm64/v8@sha256:18d23907...` manifests re-resolved unchanged. Atlas neither builds nor scans `linux/riscv64`, so the baseline advanced as a carry-forward.

#### 7.2.9. 2026-10-30 — Nginx and Python content updates

The Nginx index moved from `sha256:df221db8...` to `sha256:785835ea...` with genuinely new content:

- `linux/amd64`: `sha256:0530961f...` to `sha256:2db7d28517d1fba17c2da3210395f7be11a11b419246ad0da2edf782af72f367`.
- `linux/arm64/v8`: `sha256:84dd96a0...` to `sha256:41c8801e327f9c60c47aa700390ea5cf1862a6852bd27d103ba2cac41a7d6ec7`.

This carried nginx 1.31.6 to 1.31.8 and Alpine 3.24.2 to 3.24.3; the image was created on 2026-10-21. Pinned Trivy 0.74.0 scans used the database of 2026-10-30 01:01 UTC.

The outgoing amd64 manifest reported eight fixed HIGH or CRITICAL findings. The incoming amd64 and arm64 manifests each reported three of them:

- CVE-2026-111497 (CRITICAL) in `brotli-libs` 1.2.0-r1.
- CVE-2026-92392 in `curl` and `libcurl` 8.22.0-r0.

The update cleared CVE-2026-77214 and CVE-2026-93990 in `libexpat`, CVE-2026-88806 in `libx11`, CVE-2026-103111 in `pcre2` and CVE-2026-4775 in `tiff`. The baseline advanced because the replacement strictly reduced exposure.

The Python index moved from `sha256:02108f5d...` to `sha256:aa943ce4...` with genuinely new content:

- `linux/amd64`: `sha256:6b1f85a0...` to `sha256:1148dbb014615300fa7e713b2f94f550c0d1c69780c0805f84f093ceee34dd0b`.
- `linux/arm64/v8`: `sha256:18d23907...` to `sha256:b224e2fe306f9d303251ada22961635e5b52a69c0414a0050611be31c59f5f5b`.

Python 3.12.15 moved to 3.12.16 from `docker-library/python@3d7e95597e56a415d9e4abc0f15877e005d2cb2e`. The image stayed on Debian 13.7 and was created on 2026-10-28.

The outgoing amd64 manifest reported one fixed HIGH finding, CVE-2026-103111 in `libpcre2-8-0` 10.46-1~deb13u2. The incoming amd64 and arm64 manifests reported none. Unfixed Debian findings stayed at 44. The baseline advanced because the replacement strictly reduced exposure.


#### 7.2.10. 2026-11-08 — Nginx and Python rebuilds

The Nginx index moved from `sha256:785835ea...` to `sha256:713fc2eb...` with new content:

- `linux/amd64`: `sha256:2db7d285...` to `sha256:697b0b156c70b91130853fd0675c6be36665939d5f93dce2686be04b4c3f98a8`.
- `linux/arm64/v8`: `sha256:41c8801e...` to `sha256:5e3f1baf6e6505e8bc2b7ba50c790f94bb189b5e96c0ab2298fc745081c519a3`.

nginx stayed at 1.31.8 from `nginx/docker-nginx@6fabb4c960a02a1e576d2789974c45f4cd2aa854`. Alpine moved from 3.24.3 to 3.24.4, and the image was created on 2026-11-05. Pinned Trivy 0.74.0 scans used the database of 2026-11-07 18:32 UTC.

The outgoing amd64 and arm64 manifests each reported seven fixed HIGH or CRITICAL findings: CVE-2026-111497 in `brotli-libs`, four `libexpat` CVEs (CVE-2026-113351, -115506, -117610, -118370) and CVE-2026-92392 in `curl` and `libcurl`. The incoming manifests reported none. The baseline advanced because the replacement strictly reduced exposure.

The Python index moved from `sha256:aa943ce4...` to `sha256:4840d514...` with new content:

- `linux/amd64`: `sha256:1148dbb0...` to `sha256:05a994d2344eb364cc186910f4fc8786a38215f39f00d0acc25bff33a08f4177`.
- `linux/arm64/v8`: `sha256:b224e2fe...` to `sha256:c61cffc3bacb94ed026ff8b45d5114b7693dd0420baca0a1ace0e3d0ce9035fd`.

Python stayed at 3.12.16 from `docker-library/python@3d7e95597e56a415d9e4abc0f15877e005d2cb2e` on Debian 13.7, rebuilt on 2026-11-05. The outgoing manifests reported four fixed HIGH findings; the incoming manifests reported two. The update cleared CVE-2026-109518 in `apt` and `libapt-pkg7.0`; CVE-2026-76844 and CVE-2026-85091 in `zlib1g` remain. Unfixed Debian findings stayed at 47. The baseline advanced because the replacement strictly reduced exposure.

#### 7.2.11. 2026-11-08 — riscv64-only index

The Python index moved from `sha256:4840d514...` to `sha256:5e2bdb1b...` without changing scanned content (#988, reopened by the drift watch at 2026-11-08T10:16Z). Only `linux/riscv64` and its attestation manifest were rebuilt: the manifest changed from `sha256:97472c87b6d7...` to `sha256:78d3d1c609af...`, and the attestation from `sha256:d6b999ad4940...` to `sha256:23d38364aabe...`.

The reviewed `linux/amd64@sha256:05a994d2...` and `linux/arm64/v8@sha256:c61cffc3...` manifests re-resolved unchanged (Python 3.12.16, created 2026-11-05). Atlas neither builds nor scans `linux/riscv64`, so the baseline advanced as a carry-forward, as in §7.2.8.

#### 7.2.12. 2026-11-21 — Nginx rebuild

The Nginx index moved from `sha256:713fc2eb...` to `sha256:fb465858...` with new content:

- `linux/amd64`: `sha256:697b0b15...` to `sha256:e68702efeaad0be9ced2b4d1cedb62cd15f5d51865d913955a883f653cd9e117`.
- `linux/arm64/v8`: `sha256:5e3f1baf...` to `sha256:d9c353d322c3c8bf7247f2c432e5dedc82792bd6c361589cf6b4b9aef5eae29c`.

nginx moved from 1.31.8 to 1.31.9. Alpine stayed at 3.24.4. Pinned Trivy 0.74.0 scanned the amd64 and arm64 platform manifests for HIGH and CRITICAL vulnerabilities on 2026-11-21.

The outgoing amd64 manifest reported four fixed HIGH findings: CVE-2026-86144 in `libxml2` 2.13.9-r2 (fixed in 2.13.9-r3), and CVE-2026-125350, CVE-2026-87636 and CVE-2026-9947 in `libxslt` 1.1.43-r3 (fixed in 1.1.43-r4). The incoming amd64 and arm64 manifests report one: CVE-2026-86144. The libxslt findings are gone, and the libxml2 finding carries over unchanged. The outgoing arm64 manifest was not scanned.

The baseline advances because the replacement removes three fixed HIGH findings and adds none. No exception is added. CVE-2026-86144 stays a fixable HIGH in the base image. The remote-context final-image scan is excluded in `.container-scan-exclusions.yml`, so this finding is not gate-enforced today. It clears when upstream rebuilds with libxml2 2.13.9-r3. The next digest move needs its own review.

#### 7.2.13. 2026-11-27 — Nginx and Python rebuilds

The Build-validation drift probe failed on 2026-11-27 because `nginx:alpine` and `python:3.12-slim` both moved. `docker buildx imagetools inspect` on 2026-11-27 UTC confirmed the observed indexes. `node:20` stayed at `sha256:8f693eaa...`.

The Nginx index moved from `sha256:fb465858...` to `sha256:7fc0fb4a...` with new content:

- `linux/amd64`: `sha256:e68702ef...` to `sha256:54845972134f849c623fe5cfbedee7e1d35a5708c84a4f36bf9471a9b7aa673d`.
- `linux/arm64/v8`: `sha256:d9c353d3...` to `sha256:0479a5870f142f22fef1c11983253f4dee7fb63ed3e5483e751950493cd7812d`.

nginx moved from 1.31.9 to 1.31.10, built from `nginx/docker-nginx@d6e8ee84e5fa87b7279a3a25b0b6de7d55c24f3e` and created on 2026-11-23. Alpine stayed at 3.24.4.

Pinned Trivy 0.74.0 (`aquasec/trivy:0.74.0`, run through Docker with `--image-src remote --platform` and `--severity HIGH,CRITICAL`) scanned the incoming manifests on 2026-11-27. Each platform reported 6 fixed HIGH and 0 CRITICAL findings, all in `libxml2` 2.13.9-r3: CVE-2026-11979 (fixed in 2.13.9-r5), and CVE-2026-86138, CVE-2026-86139, CVE-2026-86140, CVE-2026-86142 and CVE-2026-86143 (fixed in 2.13.9-r4).

The outgoing `fb465858` manifests, scanned the same day, reported 7 fixed HIGH findings: the same six plus CVE-2026-86144 (fixed in 2.13.9-r3). §7.2.12 recorded one finding for these manifests on the 2026-11-21 database. The digest is unchanged, so the extra findings come from database growth. The replacement removes CVE-2026-86144 and adds no finding.

The six remaining findings are fixable, and none is CRITICAL. They are not enforced by a required check on this change. Build-validation rescans remote bases only when a service with a commit-pinned GitHub build context changes (`.github/workflows/services-lint.yml`, "Scan changed manifest-owned remote images"). The LLM Graph Builder `builds:` entries in `.container-scan-exclusions.yml` cover these contexts. The next review should record whether upstream rebuilds with fixed `libxml2`.

The Python index moved from `sha256:5e2bdb1b...` to `sha256:191083cd...` with new content:

- `linux/amd64`: `sha256:05a994d2...` to `sha256:4a68d3169325c47e1bafbb86425220f03fbdff6f079a419e8d39407183288217`.
- `linux/arm64/v8`: `sha256:c61cffc3...` to `sha256:d85015f061f0c189e6cc615135bf107d344b9eedcfaaf9d13c45aca0377c6a35`.

Python stayed at 3.12.16 from `docker-library/python@3d7e95597e56a415d9e4abc0f15877e005d2cb2e`. The incoming manifests were created on 2026-11-24 on Debian 13.8. The outgoing manifests report Debian 13.7.

Pinned Trivy 0.74.0 reported 54 HIGH and 0 CRITICAL findings on each incoming platform. One is fixable: CVE-2026-124851 in `libzstd1`, fixed in 1.5.7+dfsg-1+deb13u1. The other 53 are unfixed Debian findings, which remain visible in the scheduled scan as §7.1 describes.

The outgoing `5e2bdb1b` manifests, scanned the same day, reported 55 HIGH: the same `libzstd1` finding, CVE-2026-85091 in `zlib1g` (fixed in deb13u1), and the same 53 unfixed findings. The replacement removes CVE-2026-85091 and adds no finding. §7.2.10 recorded 47 unfixed Debian findings for the amd64 manifest on 2026-11-08. Today's rescan reports 53, so the difference is database growth. Compare only same-day scans.

Limits of this review:

- Only `linux/amd64` and `linux/arm64/v8` were inspected and scanned. Other platforms in both indexes were not compared, and they carry forward as in §7.2.8 and §7.2.11 because Atlas neither builds nor scans them.
- The repository's `.trivyignore.yaml` was applied to each incoming digest in a second pass. It matched none of these findings, so the counts are unchanged.
- The scans ran on a local Docker host, not the CI runner. They used the same Trivy version the workflows pin.

The reviewed baseline now carries these digests at `.container-scan-exclusions.yml`, in the `test_container_security.py` fixture and in the row above. The Python provenance assertions in `test_container_security.py` point at the incoming `linux/amd64` and `linux/arm64/v8` manifests recorded here.

#### 7.2.14. 2026-11-28 — python:3.12-slim republish

The Build-validation drift probe failed on 2026-11-28 because the `python:3.12-slim` index moved from `sha256:191083cd...` to `sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016`. `docker buildx imagetools inspect python:3.12-slim` on 2026-11-28 UTC confirmed the observed index. The probe reported no other drift, so `nginx:alpine` and `node:20` matched. Running `scripts.upstream_drift_watch --remote-contexts-only` after the update matched all three reviewed base digests, including the new `python:3.12-slim` index.

The index moved only on `linux/riscv64`. Its manifest changed from `sha256:78d3d1c6...` to `sha256:7f4e4d01...`, and its attestation from `sha256:23d38364...` to `sha256:c1587694...`. The new riscv64 manifest was created on 2026-11-27 at 23:27 UTC. Atlas neither builds nor scans `linux/riscv64`, so the baseline advances as a carry-forward, as in §7.2.8 and §7.2.11.

The reviewed `linux/amd64@sha256:4a68d316...` and `linux/arm64/v8@sha256:d85015f0...` manifests re-resolved unchanged. Both are Python 3.12.16 (`docker-library/python@3d7e95597e56a415d9e4abc0f15877e005d2cb2e`, created 2026-11-24) on Debian 13.8, the same content §7.2.13 reviewed. Python 3.12.16 was released on 2026-10-25 and Debian 13.8 on 2026-11-21, per python.org and debian.org.

Pinned Trivy 0.74.0 (`aquasec/trivy:0.74.0`, run through Docker with `--image-src remote --platform` and `--severity HIGH,CRITICAL`, JSON output, no `--exit-code`) scanned both indexes on 2026-11-28. All four scans exited 0, so each is a completed result:

- New `5b5fe805`, `linux/amd64`: 54 HIGH, 0 CRITICAL, 1 fixable.
- New `5b5fe805`, `linux/arm64/v8`: 54 HIGH, 0 CRITICAL, 1 fixable.
- Outgoing `191083cd`, `linux/amd64`: 54 HIGH, 0 CRITICAL, 1 fixable.
- Outgoing `191083cd`, `linux/arm64/v8`: 54 HIGH, 0 CRITICAL, 1 fixable.

On each platform, the new and outgoing finding sets match by CVE ID, package, severity and fixed version. The one fixable finding is CVE-2026-124851 in `libzstd1`, fixed in 1.5.7+dfsg-1+deb13u1. The other 53 are unfixed Debian findings. The outgoing count of 54 matches the same manifests scanned in §7.2.13.

Limits of this review:

- Only `linux/amd64` and `linux/arm64/v8` were compared and scanned. The `linux/riscv64` change was not scanned, and it carries forward as in §7.2.8 and §7.2.11.
- The repository's `.trivyignore.yaml` was not applied in this pass, so the counts are unfiltered.
- The scans ran on a local Docker host, not the CI runner. They used the same Trivy version the workflows pin.

The reviewed baseline now carries `sha256:5b5fe805...` at `.container-scan-exclusions.yml`, in the `test_container_security.py` fixture and in the row above. The Python provenance assertions in `test_container_security.py` still point at the incoming `linux/amd64` and `linux/arm64/v8` manifests recorded here, and the test now also checks for this section's heading.

#### 7.2.15. 2026-12-09 — Nginx rebuild

The Build-validation drift probe failed on PR #2333 because the `nginx:alpine` index moved from `sha256:7fc0fb4a...` to `sha256:15306c4d74667b1bc983f3683fd35331b2eceb1325c860df6905b568b3a0ebbb`. `scripts.upstream_drift_watch --remote-contexts-only` reported no other drift. The new index carries new content:

- `linux/amd64`: `sha256:54845972...` to `sha256:fce2b71d84902b403d4049ba71a7d04131a6f22e9d3229bca6bbd9e9bb367b3e`.
- `linux/arm64/v8`: `sha256:0479a587...` to `sha256:a8fb18930226142341addf4d27fec1a9960d21391d1240e3ece1a2b694624ec8`.

nginx moved from 1.31.10 to 1.31.11. Alpine stayed at 3.24.4. Pinned Trivy 0.74.0, run through Docker on 2026-12-09, scanned the platform manifests for HIGH and CRITICAL vulnerabilities.

The outgoing amd64 manifest reported 13 fixed HIGH findings. Six are in `libxml2` 2.13.9-r3 (CVE-2026-11979, -86138, -86139, -86140, -86142, -86143). Four are in `libcrypto3` and `libssl3` 3.5.9-r1 (CVE-2026-107494, -124709). Three are CVE-2026-140044 in `busybox`, `busybox-binsh` and `ssl_client` 1.37.0-r31. The incoming amd64 and arm64 manifests report only CVE-2026-140044, on the same three packages, fixed in 1.37.0-r32. The outgoing arm64 manifest was not scanned.

The baseline advances because the replacement removes the libxml2 and OpenSSL findings and adds none. No exception is added. CVE-2026-140044 stays a fixable HIGH in the base image. The remote-context final-image scan is excluded in `.container-scan-exclusions.yml`, so it is not gate-enforced today. It clears when upstream rebuilds with busybox 1.37.0-r32.

#### 7.2.16. 2026-12-14 — Nginx index re-attestation

The Build-validation drift probe failed on PR #2343, the release of #682, and again on its rerun. The cause is that the `nginx:alpine` index moved from `sha256:15306c4d...` to `sha256:25a0ee12...`. `docker buildx imagetools inspect nginx:alpine` on 2026-12-14 UTC confirmed the new index. Both platform manifests are unchanged from §7.2.15: `linux/amd64` is `sha256:fce2b71d...` and `linux/arm64/v8` is `sha256:a8fb1893...`. Only the index was re-attested, so the image content is still nginx 1.31.11 on Alpine 3.24.4.

Pinned Trivy 0.74.0 (`aquasec/trivy:0.74.0`, run through Docker on 2026-12-14 with `--image-src remote --platform linux/<arch> --severity HIGH,CRITICAL`) scanned the incoming and outgoing manifests on the same day. Each platform reports 3 fixed HIGH and 0 CRITICAL findings: CVE-2026-140044 in `busybox`, `busybox-binsh` and `ssl_client` 1.37.0-r31, fixed in 1.37.0-r32. The incoming and outgoing results match exactly.

The refresh moves the reviewed digest at `.container-scan-exclusions.yml`, the `test_container_security.py` fixture and the LLM Graph Builder row above. It adds no exception and changes no finding. CVE-2026-140044 stays a fixable HIGH until upstream rebuilds with busybox 1.37.0-r32, as §7.2.15 records.

Limits of this review: only `linux/amd64` and `linux/arm64/v8` were scanned. The scans ran on a local Docker host, not the CI runner, with the Trivy version the workflows pin.

#### 7.2.17. 2026-12-19 — python:3.12-slim rebuild

The Build-validation drift probe failed on PR #2406, the release of #1033. The `python:3.12-slim` index moved from `sha256:5b5fe805...` to `sha256:0f59c3b79279cf86522808185036a94dea807d1588f3c954763aeb2b380e15d6`.

`docker buildx imagetools inspect` shows new `linux/amd64` and `linux/arm64/v8` manifests: `sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd` and `sha256:94f81d83e0b4004eac3b36d9895112740bd9d5524a2981fe6fb7b3e4324f7170`. Both were built on 2026-12-19 from the same source, `docker-library/python@3d7e95597e56a415d9e4abc0f15877e005d2cb2e`. Both still run Python 3.12.16 on Debian 13.8. The other platform manifests are unchanged.

Pinned Trivy 0.74.0 (`aquasec/trivy:0.74.0`, run through Docker with `--image-src remote --platform` and `--severity HIGH,CRITICAL`, JSON output, no ignore file) scanned both indexes on 2026-12-19. All four scans exited 0:

- New `0f59c3b7`, `linux/amd64`: 49 HIGH, 0 CRITICAL, 0 fixable.
- New `0f59c3b7`, `linux/arm64/v8`: 49 HIGH, 0 CRITICAL, 0 fixable.
- Outgoing `5b5fe805`, `linux/amd64`: 60 HIGH, 0 CRITICAL, 11 fixable.
- Outgoing `5b5fe805`, `linux/arm64/v8`: 60 HIGH, 0 CRITICAL, 11 fixable.

The rebuild adds no finding on either platform. It removes the 11 fixable findings: CVE-2026-107494 and CVE-2026-124709 (OpenSSL), CVE-2026-124851 (`libzstd1`), CVE-2026-136270 (glibc) and CVE-2026-150246 (`login.defs`, `passwd`). The 49 remaining findings are unfixed Debian findings, the same on both indexes.

The refresh moves the reviewed digest at `.container-scan-exclusions.yml`, the `test_container_security.py` fixture and the LLM Graph Builder row above. The Python provenance assertions now point at this section and the new manifests. Limits of this review: only `linux/amd64` and `linux/arm64/v8` were scanned, on a local Docker host rather than the CI runner, with the Trivy version the workflows pin.

#### 7.2.18. 2026-12-19 — python:3.12-slim index updates

Upstream published the 2026-12-19 rebuild one platform at a time, so the `python:3.12-slim` index moved twice more that day after §7.2.17. The `linux/386`, `linux/arm/v7` and `linux/s390x` builds moved it to `sha256:83a3d520...`, and release PR #2406 failed the drift probe. The `linux/arm/v5` and `linux/ppc64le` builds then moved it to `sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14` at 11:09 UTC.

`docker buildx imagetools inspect` shows that both indexes carry the same `linux/amd64` and `linux/arm64/v8` manifests reviewed in §7.2.17: `sha256:c0f2c86b...` and `sha256:94f81d83...`. Atlas builds only those two platforms, so the §7.2.17 scan results still apply. The changed platforms were not scanned, as in §7.2.8, §7.2.11 and §7.2.14.

`linux/riscv64` was still the 2026-11-28 build at this update. When it is rebuilt, the index will move again without changing the reviewed manifests.

## 8. 2026-09-20 TrueForge Adoption (#1159)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| TrueForge agent-runtime image | `tfy.jfrog.io/tfy-images/trueforge:0.2.0-8b1d98e` (index digest `sha256:db9de64e1ff354a858dc646f23cf16c70e300c457acb86527e4a0b1cd556f573`, single-platform `linux/amd64` OCI image manifest) | `docker buildx imagetools inspect` on 2026-09-20; upstream GitHub releases re-checked the same day — `@truefoundry/trueforge@0.2.0` (2026-09-18) is the newest release, so the pin is current at adoption | The adoption review found 25 unique HIGH findings and no CRITICAL findings. See [adoption evidence](#81-trueforge-adoption-evidence) for platform, reachability and expiry qualifications. | `services/trueforge/service.yml` (pin + platform), `.trivyignore.yaml` (25 purl-scoped entries with per-cluster reachability statements), `scripts.container_security` schema/expiry/duplicate gates, and the required "Scan changed manifest-owned remote images" CI step. Controller and init containers reuse this same image (no additional remote contract). |


### 8.1. TrueForge adoption evidence

Anonymous pull from `tfy.jfrog.io` succeeds without credentials. The tag embeds the build hash, making it effectively immutable. The recorded digest is the review reference for the next bump.

The image is amd64-only; the manifest declares `platform: "linux/amd64"`. The required remote-image scan therefore attempts exactly one platform, following the Chatterbox/Docling precedent. It runs emulated on Apple Silicon.

A pinned Trivy 0.74.0 scan reports 25 unique HIGH findings and 0 CRITICAL findings. The Debian 12 base findings comprise:

- Five util-linux advisories across eight base packages.
- Eight perl-base advisories.
- zlib1g's MiniZip CVE, ncurses, systemd libs, gzip and libacl1.

Those findings have no fixed Debian 12 package. Three additional libpcre2 findings have a Debian fix (`10.42-1+deb12u1`) but await an upstream image rebuild (the #1002 wave).

Three upstream-bundled node_modules packages carry four advisories: two in brace-expansion 5.0.7, one in ip-address 10.2.0 and one in node-tar 7.5.19. Their fixes need the next TrueForge release.

All 25 findings have purl-scoped exceptions expiring 2026-12-09. Upstream releases roughly daily; clearance should come through a reviewed pin bump, not exception renewal.

## 9. 2026-10-28 Docling dependency repair

### 9.1. Current package contract

Both providers pin `docling==2.144.0` and resolve `docling-slim==2.144.0`.
This is the first Docling release that admits huggingface-hub 2.x, which Transformers 5.25.0 requires (CVE-2026-145808, 2026-12-23).
The evidence in 9.2 was gathered on Docling 2.142.0 and IBM models 4.0.4.
The July record above retains its historical version and evidence.

The locks use IBM models 4.0.5, parse 7.22.4, core 2.104.0 and doclang 0.8.0.
Parse, core and doclang are the earliest compatible family updates that admit Pillow 13.0.0.
IBM models 4.0.5 is the first release that also admits huggingface-hub 2.x.
Torch 2.13.0, torchvision 0.28.0 and the GPU base image remain unchanged.
Localhost requires Python 3.11 or later.

The inputs preserve patched certifi, setuptools, fsspec, Transformers and accelerate floors.
Pillow 13.0.0 and filelock 4.2.1 apply to GPU and localhost.
The Python 3.11 minimum removes the former localhost filelock 3.29.0 branch.

The [Docling metadata](https://pypi.org/pypi/docling/2.144.0/json),
[slim metadata](https://pypi.org/pypi/docling-slim/2.144.0/json) and
[parse metadata](https://pypi.org/pypi/docling-parse/7.22.4/json) define the required companions.
The [core metadata](https://pypi.org/pypi/docling-core/2.104.0/json) and
[IBM models metadata](https://pypi.org/pypi/docling-ibm-models/4.0.5/json) admit Pillow 13.

### 9.2. Local evidence and qualification limits

The Linux GPU closure reproduces all 131 pins byte-for-byte with frozen constraints.
This verifies dependency resolution; no GPU image installation or inference ran.

Fresh native macOS installations on Python 3.11 and 3.12 each contain 114 packages and pass dependency consistency checks.
On each interpreter, real core 2.104.0 tests cover 48 formula, export and chunk combinations, plus reload and deployment-import cases.
All four exports pass with warnings as errors through their direct APIs.
The earlier core 2.99.0 qualification established byte parity between the deprecated DocTags alias and its replacement.

Sixty real converter configurations pass on each tested macOS interpreter with network access blocked.
No pipelines initialize, conversions run or model downloads occur in those checks.

Counts below compare each lock with the committed `docling==2.102.1` baseline (`775c9056`).
The GPU lock moves from 127 to 131 pins and changes 10 versions.
They are certifi, doclang, docling, docling-core, docling-ibm-models, docling-parse, docling-slim, filelock, Pillow and setuptools.
It adds langcodes, language-data, marisa-trie, olefile and python-oxmsg, and removes jsonlines.

The localhost lock moves from 134 to 137 records and changes 12 versions: those ten plus fsspec and RapidOCR.
It adds the same five names and a macOS-only SciPy 1.16.0 record.
It removes jsonlines and the Python 3.10 backports exceptiongroup and tomli.

The former SciPy 1.15.3 macOS wheel fails direct native import independently of Docling on this host.
Localhost resolves SciPy 1.16.0 on macOS.
Other platforms retain 1.15.3; their native wheel behavior was not retested.

### 9.3. Remaining advisory findings

Before the Python 3.11 minimum change, scoped GPU audits fell from 59 to 38 advisory records.
Explicit Python 3.10 localhost requirements fell from 60 to 41 records.
Localhost Python 3.12 Linux and native macOS requirements each retained 38 records.
These counts describe the dated pre-floor audit, not the revised project, every deployment or future advisory state.

The pre-floor findings concerned Pillow 12.3.0 and, on Python 3.10, filelock 3.29.0.
After the Python minimum changed, a fresh audit still found 39 Pillow advisory records per provider.
The former Docling family required Pillow below 13, so the Python minimum change alone did not remove those findings.

After the family update, scoped audits reported no findings across the 131 GPU pins and 114 native localhost packages.
These results describe the reviewed closures on 2026-10-28; they do not cover every deployment or future advisory state.
No advisory exceptions were added.

The audit tool skips export rows whose markers fail on its own host.
The CI audit therefore projects the localhost export onto Linux x86_64, Linux aarch64 and macOS arm64 with CPython 3.11.
It audits each target separately, so the macOS-only SciPy branch is covered.
On 2026-10-29 the targets selected 133, 133 and 114 packages and reported no advisories.

Authentication and request bounds do not establish safety against every parser issue.

## 10. 2026-10-28 Local Deep Researcher serving repair

### 10.1. Current package contract

The combined lock requires `langgraph-api>=0.15.9` and `opentelemetry-api>=1.45.1` on Python 3.11 or later.
Both floors use uv's own rendering, `name>=x ; python_full_version >= '3.11'`.
A refresh therefore validates the `uv add` output it writes.
LangGraph API resolves to 0.15.9 with runtime-inmem 0.35.0.
OpenTelemetry's stable packages resolve to 1.45.1 and matching beta packages to 0.66b1.

The [LangGraph API advisory](https://github.com/advisories/GHSA-4hm6-w6qq-w73v) is fixed in 0.15.0.
Version 0.15.9 also admits the telemetry family required by the [OpenTelemetry fix](https://github.com/advisories/GHSA-xcq7-p3pf-p88h).
Earlier 0.15 releases retain a Prometheus exporter constraint that excludes that family.

Counts below compare the export with the committed baseline (`775c9056`).
Seventeen package versions change, and two OpenTelemetry exporter packages are new.
They include langgraph-cli 0.4.31 to 0.4.32 and langgraph-sdk 0.3.15 to 0.4.6.
They also include langgraph 1.1.3 to 1.2.11 and langgraph-prebuilt 1.0.8 to 1.1.0.
On Python 3.11, websockets moves from 17.1 to 16.1.1, the version Python 3.10 already used.

The upstream commit, upstream lock digest and Python 3.11 image remain unchanged.
The combined project's upstream-shaped Python 3.10 metadata remains intact.

The committed export is rendered by uv 0.11.19, the version CI pins.
uv 0.13.5 renders one pycparser marker differently, so the byte-equivalence check needs the pinned uv.

### 10.2. Local runtime evidence

A fresh native macOS Python 3.11 environment installs all 113 selected packages and passes dependency consistency checks.
The pinned, patched research graph preserves its one-loop and three-loop outputs with controlled model and search responses.

The real server packages pass health, thread creation, streaming, state retrieval, deletion and CORS checks through an in-process HTTP transport.
The fixture runs the actual server lifecycle and in-memory worker, then closes them.
No network connections, real models, search services or shared stack participate.

Ordinary trace propagation, span creation and OTLP serialization pass with warnings as errors.
The actual HTTP exporter uses a controlled transport; no telemetry leaves the fixture.
The graph retains an upstream configuration-schema deprecation warning.
No warning filters were added.

Linux Python 3.11 closure compilation selects 114 packages on both container architectures.
Resolution and native macOS fixtures do not establish a cold-start container qualification or live LiteLLM/SearXNG behavior.
The service remains experimental.

### 10.3. Deterministic advisory coverage

The runtime audit explicitly selects Linux CPython 3.11 dependencies for x86_64 and aarch64.
It sends marker-free exact pins to the audit tool and requires an exact matching package/version response.
Missing, skipped, duplicate, unexpected or mismatched results fail the check.
Unsupported marker contexts and conflicting selected versions also fail.

The earlier external Python 3.10 audit tool omitted the serving branch despite the bootstrapper's Python 3.11 minimum.
That omission prevented its strict mode from detecting the missing dependencies.
The explicit target selection removes this dependence on the audit tool's interpreter and host platform.

The approved online checks found two unreviewed advisories in the previous research-service graph.
On 2026-10-30 the registered online audit ran against the committed lock with `pip-audit` 2.10.0, the version CI pins.
It covered all 114 projected package/version pairs for both container architectures and reported no advisory.
This is dated evidence, not a future advisory guarantee.
No advisory exceptions were added.

## 11. 2026-11-01 Maintenance Pass

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| Docker Compose inline `configs` content | Minimum v2.23.1, recommended v2.26.0 | Docker's [configs reference](https://docs.docker.com/reference/compose-file/configs/), read on 2026-11-01, says inline `content` was introduced in Compose 2.23.1 | `services/langfuse/compose.yml` declares a top-level `configs` entry with inline `content`. `docker-compose.yml` always includes that fragment, so Compose 2.20.3 to 2.23.0 cannot load the project, even with Langfuse disabled. | `DockerManager.MIN_COMPOSE_VERSION` and `test_start_dependency_preflight.py` enforce 2.23.1; operator docs use the same floor. Not executed against an older Compose binary. |

## 12. 2026-11-14 Runtime-lock advisory review (#1895)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| Runtime-lock exceptions in `scripts/audit_runtime_locks.py` | Entries expire 2027-02-09, except the orjson interim exception (#2336), which expires 2027-01-09. The Docling localhost Python 3.11.4 exception retired on 2026-11-25 with the Python 3.11.5 floor. | `pip-audit` on each lock and each Docling platform target, 2026-11-14. | Every entry must match a live finding on its own target. The audit fails on an unreviewed or stale entry. | Owner renewed the six on 2026-11-12. Owner approved the Docling exception on 2026-11-14. `scripts.audit_runtime_locks` exits 0. Owner approved the orjson interim exception on 2026-12-10 (#2336); the Ray exception (#2334) keeps 2027-02-09. |
| soupsieve in the Airflow, JupyterHub and Docling GPU locks | 4.1 | PyPI: 4.1 needs Python 3.11.5 or later. CVE-2026-126190 is fixed in 4.0.0. CVE-2026-126192 is fixed in 2.10.0. | `uv pip compile` with the other pins held. The x86_64 and aarch64 outputs are identical. | Clears CVE-2026-126190 and CVE-2026-126192 in each lock. |
| soupsieve in Docling localhost | 4.1.3 on every target. `requires-python` raised to `>=3.11.5` on 2026-11-25. | PyPI: 3.0.2 and later need Python 3.11.5. | `uv lock` with uv 0.13.5 (revision 5) drops the 3.11.0 to 3.11.4 fork. | The 2.10 fork and its three-advisory exception are retired. Dependabot 1299, 1313 and 1314 close once main carries the floor (refs #1894). |
| dnspython, OpenTelemetry and tornado in Airflow, JupyterHub, Backend and MCP servers runtime | dnspython 2.9.2. opentelemetry-api 1.45.2 with the SDK, exporter and proto family at 1.45.2 and beta packages at 0.66b2. tornado 6.6.1. | Advisories CVE-2026-128089, CVE-2026-126360 and CVE-2026-126347, found by the audit on 2026-11-14. | Lock resolution for both platforms. Declared floors in the Airflow, JupyterHub and Backend requirements carry the fixed versions. | Moved to the fixed releases. Images were not rebuilt in this change. |

## 13. 2026-11-14 Trivy exception renewal (#1972)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| Trivy exceptions in `.trivyignore.yaml` expiring 2026-11-30 | 23 rows, renewed to 2027-02-12 | Owner approval on 2026-11-14, 90 days. gosu: newest Postgres Alpine tags still ship gosu built with Go 1.24.6. Langfuse 3.227.0 clears `migrate`; tracked in #931. | `load_exceptions` passes on 2026-11-30 and 2026-12-01. `test_container_security.py` passes, 118 of 118. | Renewed in each row's statement. Remaining fixes: gosu upstream (no release), libthrift upstream (#996), Langfuse major move (#931). |
| Build exclusions in `.container-scan-exclusions.yml` expiring 2026-11-30 | 4 rows (2 CUDA images, 2 neo4j llm-graph-builder Dockerfiles), renewed to 2027-02-12 | Owner approval on 2026-11-14, 90 days. Reasons unchanged: CUDA builds exceed the hosted runner profile; the neo4j builds need a separately pinned source archive. | `load_build_exclusions` passes on 2026-11-30 and 2026-12-01. | Renewed in each row's reason. Tracked under #1002. |
| Trivy exceptions in `.trivyignore.yaml` expiring 2026-12-09 to 2026-12-30 | 372 rows (325 due 2026-12-09, 7 due 2026-12-26, 8 due 2026-12-28, 32 due 2026-12-30), renewed to 2027-02-12 | Owner approval on 2026-11-14, 90 days, recorded in each row's statement. Reachability and fix status are unchanged from the earlier review. | `load_exceptions` passes on 2026-11-30, 2026-12-09, 2026-12-31 and 2027-01-15. `test_container_security.py` passes. | Renewed per row. Each row still needs its own fix or removal before 2027-02-12. |

## 14. 2026-11-15 MLflow 3.17.2 review (#1948)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| MLflow image (`MLFLOW_IMAGE`) | `ghcr.io/mlflow/mlflow:v3.17.2`, moved from v3.16.1 | Image pulled 2026-11-15: Python 3.11.15, MLflow 3.17.2, SQLAlchemy 2.1.5. Fixes CVE-2026-116692 (CRITICAL), CVE-2026-116690 and CVE-2026-53995 (HIGH). | Guard tests; `pip check` in the built image; guard smoke on the built image; Trivy 0.74.0 with `--ignore-unfixed` and `.trivyignore.yaml`, 0 fixable HIGH or CRITICAL findings. | Moved in `service.yml`, `compose.yml`, the Dockerfile and the `atlas_server.py` guard. Old value listed in `RETIRED_DEFAULTS`. License record pins LICENSE at commit `d0b397f8`. |
| MLflow route table, 3.16.1 to 3.17.2 | 356 Flask rules, identical in both. 3.17.2 adds `/health`, `/api/3.0/mlflow/server-info`, `/ajax-api/3.0/mlflow/server-info` and two `/gateway` routes. | Route tables of both wheels diffed on 2026-11-15. | Denylist run over every route on both versions. Every gateway route is closed; the three new read-only routes stay open. | MLflow's code says server-info carries no secrets, credentials, tenant data or internal addresses. Assistant and MCP access routes were open on 3.16.1 too and are now closed. |
| Postgres driver | Explicit `postgresql+psycopg2://` in both MLflow store URIs. | SQLAlchemy 2.1.5 selects psycopg 3 for a bare `postgresql://` URL. | Dockerfile dialect check and smoke driver probe. MLflow's URI classifier matches the scheme by prefix. | Atlas installs `psycopg2-binary`, so the explicit driver keeps the audited pin in use. |
| MLflow overlay pins | GitPython 3.2.1, sqlparse 0.6.1 (from 0.6.0 on 2026-12-23, CVE-2026-112307), pillow 13.0.0, pyasn1 0.6.5, aiohttp 3.14.4, certifi 2026.10.19 | MLflow 3.17.2 declares `gitpython<4,>=3.1.9` and `sqlparse<1,>=0.4.0`. The 3.17.2 base ships aiohttp 3.14.5. | `pip check` clean in the built image. Trivy has no fixable finding for these packages. | Overlay still pins aiohttp 3.14.4, one patch below the base. Raising that pin is a follow-up. |




## 15. 2026-11-15 Promptfoo recipe advisories (#1894)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| Promptfoo recipe lock (`examples/promptfoo-security`) | Promptfoo 0.124.1 kept. Nine npm findings accepted for the example. | `npm view promptfoo` on 2026-11-15: 0.125.1 is the newest release. It pins @hono/node-server 2.1.5 exactly, minimatch ^10 and glob ^13. | `npm audit --package-lock-only`: nine findings. Overrides clear them to zero, but they break declared ranges, and the macOS qualification cannot run here (#2029). | Owner decision on 2026-11-15 (#1894). Recorded in `examples/promptfoo-security/README.md`. The lock is outside the runtime audit, and no CI job runs npm audit on it. |
| Promptfoo recipe lock (`examples/promptfoo-security`), 2026-12-07 | Promptfoo 0.126.0 (Dependabot #2233, #2239). mongoose 9.13.2, engine.io 6.6.13, fast-xml-parser 5.12.1, glob 14.0.8 and minimatch 11.0.11 (Dependabot #2322, #2234, #2236, #2238). | Dependabot proposal; `npm view promptfoo version` reports 0.127.0 as newest (not taken). | `npm audit --package-lock-only`: 20 advisories before, 7 after (cross-spawn, basic-ftp, ws, pinned by Promptfoo's children). `qualify_macos.py` now expects 0.126.0; the macOS qualification is still open (#2029). | Covered by the owner's acceptance for this example (#1894). |
| Promptfoo recipe lock (`examples/promptfoo-security`), 2026-12-23 | semver 7.8.6, parse5 8.1.1 with entities 9.0.0, and hono 4.13.28 (Dependabot #2370, #2418, #2427). Promptfoo stays at 0.126.0. | Dependabot proposals. Only these four packages change in the lock. | `npm audit --package-lock-only`: 10 advisories before, 7 after (cross-spawn, basic-ftp, ws). `npm install --package-lock-only` leaves the lock unchanged. The recipe was not run. | Covered by the owner's acceptance for this example (#1894). |
| Promptfoo recipe lock (`examples/promptfoo-security`), 2026-12-26 (#2339) | Promptfoo 0.127.0. Scoped override `@opencode-ai/sdk` → `cross-spawn` `^7.1.1`. In range: engine.io-client 6.6.7 → 6.6.9, socket.io-adapter 2.5.8 → 2.5.9, cross-spawn 7.0.6 → 7.1.2. Transitive majors: basic-ftp 5.3.1 → 6.2.8, quickjs-wasi 2.2.0 → 3.11.0. | `npm view promptfoo version` on 2026-12-26: 0.128.0 is newest, not taken. | `npm audit --package-lock-only`: 10 advisories before, 0 after. The lock was regenerated with npm 11.20.0. The recipe was not run. | Upgrade chosen (option 1 of #2339). Not live-verified until the macOS qualification passes (#2029). |

## 16. 2026-11-15 Blender 4.5 LTS for asset-baker (#1905)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| Blender (`ASSET_BAKER_BLENDER_VERSION`, `ASSET_BAKER_BLENDER_SHA256`) | 4.5.16 LTS, linux-x64 `23432b06…b10c11`, moved from 4.3.2 | Newest 4.5 LTS build on download.blender.org on 2026-11-15, checksum matched Blender's published `.sha256`. | Archive SHA-256 check. `blender -b --version` in the built image. Real headless bake in the 121-test asset-baker suite. | Blender's bundled certifi 2026.10.19 contains no emSign ECC Root CA - G3 in either copy (main and pip-vendored). |
| Blender-bundled pip, setuptools, urllib3 | pip 26.3 (installer pin), setuptools 84.1.0, urllib3 2.8.0 from `requirements-blender-locked.txt` | Trivy 0.74.0, HIGH and CRITICAL, `--ignore-unfixed`, against `.trivyignore.yaml`. Before the upgrade the image had 10 live findings in the bundled packages. | `pip check` in Blender's Python. Trivy: 0 fixable findings after the rebuild. | Runtime audit scans the new lock. The 11 exception rows scoped to `opt/blender/4.3/` are removed because their paths no longer exist. |
| blender-mcp `managed-localhost` bridge | Not changed in this review | The bridge was verified live on Blender 4.3.2. Blender is not installed on this host, so the 4.5 bridge was not run live. | Not run. | Done 2026-11-22, see section 23: live bridge run on 4.5.16 before this is called done. |

## 17. 2026-11-15 ComfyUI certifi overlay (#1905)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| ComfyUI ai-dock runtime, `certifi` | 2024.8.30 frozen by `ai-dock-v2-cpu-22.04-v0.2.7.txt`. Overlay `certifi==2026.10.19` (`--require-hashes`, `--no-deps`). | PyPI: 2026.10.19 is the release that omits the emSign ECC Root CA - G3. Its wheel digest is `42d35340…`. | `test_comfyui_container_provision.py`, `test_comfyui_manifest_generation.py` and `test_comfyui_custom_node_locks.py` pass (131 tests). Runtime audit scans the overlay lock. | Documented exception to the AI-Dock frozen-version rule, recorded in `services/comfyui/README.md`. The generator publishes the overlay under its SHA-256. A missing or altered overlay fails provisioning closed. Container sources only. The managed MPS host is not covered. |
| ComfyUI live check | Not run here. The ai-dock image is not pulled. | Not applicable. | Provisioning with the overlay in a running container. | Open: run the ComfyUI container and confirm the overlay installs and `certifi` reports 2026.10.19. |

## 18. 2026-11-21 LiteLLM /metrics requires a key (#1486)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| LiteLLM `/metrics` (`litellm_settings.require_auth_for_metrics_endpoint`) | Pinned image `ghcr.io/berriai/litellm:v1.83.14-stable.patch.2`, which reads the key from `litellm_settings`. | Source read from the pinned image on 2026-11-21. The middleware returns 401 without a key. | `test_prometheus_litellm_metrics_token.py` asserts the setting. | Unauthenticated `/metrics` with a cross-origin `*` was reproduced on 2026-10-08 (#1486). |
| Prometheus scrape credential (`litellm_metrics_token` secret) | `start.py` writes `volumes/prometheus/litellm-metrics-token` from `LITELLM_MASTER_KEY`, mode 0644. Compose mounts it read-only at `/run/secrets/litellm_metrics_token`. | Not applicable. | Token contents, mode and fail-closed behaviour are unit tested. The fragment baseline lists the secret. | Owner choice on 2026-11-21: a generated credentials file. The master key is held by the Prometheus container. Anyone with local read access to the volume directory can read it. |
| Prometheus config validation (`promtool check config`) | prom/prometheus:v2.55.1 | Not run. The Docker daemon returned HTTP 500 on `_ping` during this change. | Not run. | Open: run `promtool check config` and confirm the `litellm` target is UP after a restart. |
| LiteLLM live check | Not run. | Not run (same Docker outage). | Unauthenticated request returns 401. Bearer master key returns 200. | Open: run the check once Docker is back. |

## 19. 2026-11-21 Dependabot runtime-lock takes (#1895)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| Airflow overlay lock: virtualenv, fsspec | virtualenv 21.14.10 to 21.14.13 (floor raised to `>=21.14.13`). fsspec 2026.7.0 to 2026.9.0. | PyPI release metadata, 2026-11-21. Dependabot PRs #2062 and #2063 proposed these. Both are in range and have no cap in the Airflow graph. | `scripts.check_runtime_locks`; `scripts.audit_runtime_locks`; floor and lock-audit tests (276 pass). | Taken by hand on develop. The PRs are closed as superseded. |
| Parakeet MLX lock: fsspec | fsspec 2026.7.0 to 2026.9.0 (aarch64-apple-darwin) | PyPI release metadata, 2026-11-21. Dependabot PR #2073 proposed it. The MLX lock has no Lightning or NeMo, so the GPU cap does not apply. | Lock checker; audit | Taken by hand. PR #2073 is closed as superseded. |
| Docling GPU lock: mail-parser | mail-parser 4.5.0 to 4.6.3 | PyPI release metadata. Dependabot PR #2074 proposed it, and the PR body names no advisory ids. | Lock checker; audit | Taken by hand, pinned to 4.6.3 (the release the PR reviewed). PR #2074 is closed as superseded. |
| Docling localhost uv.lock: mail-parser | mail-parser 4.4.0 to 4.6.3. The 4.6.3 block is spliced from PR #2075's branch. | `uv lock --upgrade-package` picked 4.11.0, which is not the reviewed release. The spliced block has no dependencies. | `uv lock --check` passes. | Taken by hand. PR #2075 is closed as superseded. |

## 20. 2026-11-21 ragas 0.4.4 take (#1895)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| Backend runtime, backend test and JupyterHub locks: ragas | ragas 0.4.3 to 0.4.4 (final), PYSEC-2026-3046 exception retired from the backend, backend-test and JupyterHub audit specs | PyPI release metadata, 2026-11-21. 0.4.4 uploaded 2026-11-14. pip-audit reports 0.4.3 as PYSEC-2026-3046 with no fix version and 0.4.4 with no findings. | `scripts.check_runtime_locks`; `scripts.check_test_locks`; `scripts.audit_runtime_locks`; `bootstrapper/tests` (634 pass, 8 skip); backend `tests/test_rag_eval_service.py` on ragas 0.4.4 (11 pass, `-W error`). | Hand-taken on develop, replacing Dependabot PRs #2065 (backend) and #2067 (JupyterHub). The `langchain-community<0.4` cap is kept: 0.4.4 guards its vertexai import, so the cap is a deliberate hold for the LangChain 1.x pass. |
| ragas 0.4.4 live path: `llm_factory` through LiteLLM | OpenAI-compatible client to LiteLLM, unchanged | The #2065 PR body (rc1 notes) describes a `max_completion_tokens` change for dotted GPT models on the OpenAI path. The final 0.4.4 changelog was not checked. | Live LiteLLM run of `POST /api/rag/evaluate` | Pending. Docker is unresponsive, so the live run is blocked. #1895 stays open until it passes. |

## 21. 2026-11-22 LiteLLM 1.84.0 pin (#1486)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---:|---|---|---|
| LiteLLM image (`LITELLM_IMAGE`) | `ghcr.io/berriai/litellm:v1.84.0`, index digest `sha256:29252f25ed1b538d44f6b76ec97412c5537a180b39ede744b9f3e86ffdd278f5`. Replaces `v1.83.14-stable.patch.2` (digest `sha256:73cbb215d3d43ae5b42816217b200386eb08d567767fcb36cba163152c5f3c79`). | Earliest stable release with the fix. 1.83.14 and every 1.83 patch, including `stable.patch.3`, carry the body-consuming middleware. 1.84.0rc1 is the first release with the fix, and it is a prerelease, so it is not used. | PyPI `litellm==1.84.0` and GitHub tag `v1.84.0` (commit `e1fc955464bf493c15aef08f98e0e22bdf24d4cf`) have identical `prometheus_auth_middleware.py`, and it buffers and replays the body. | Owner choice (a) on #1486. The fix is verified live (below). Tag naming changes: from 1.84.0 the `-stable` suffix is dropped. |
| LiteLLM behaviour changes (upstream 1.84.0 notes and source) | `require_auth_for_metrics_endpoint` defaults to `True`; Atlas sets it explicitly. The master key now appears as alias `litellm_proxy_master_key`, not its SHA-256. Four additive Prisma migrations run at startup. | Read from the 1.84.0 wheel and the official release notes. | Atlas config in `bootstrapper/utils/litellm_settings.py`; no Atlas code reads the hash alias. | Nothing dropped or renamed. Grafana's LiteLLM dashboard metric names survive; label values for LiteLLM-side rejects change. Rollback to 1.83.14 after migration is untested. |
| Live checks, 2026-11-22, stack on the new image | Stack relaunched from `fix/1486-litellm-1-84`. | Container healthy within 110 s. | Unauthenticated `/metrics/` returns 401 in 4 ms with no `Access-Control-Allow-Origin` header. Bearer master key returns 200 in 6 ms with 72 `litellm_` series. Prometheus `litellm` target UP. `promtool check config` passes. Model list returns 20 models. The live RAG evaluation through LiteLLM returns 200 with the same scores as on 1.83.14. | Closes the #1486 live checks that failed on 1.83.14. |

## 22. 2026-11-22 n8n 2.48.7 with n8n-workflow 2.48.3 (Dependabot #2061)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| n8n server and init images (`N8N_IMAGE`, `N8N_INIT_IMAGE`) | `n8nio/n8n:2.48.7`, index digest `sha256:fabce3e9678a07d2dde83bd8f5124017f3ec457d0a3fc6b63bb4cec465d63861`. Replaces `n8nio/n8n:2.28.2` (digest `sha256:08b9411994c0d091c5cc0969ee9edcb85b5e79f26640703c0c342076ac6f2b17`). | Newest 2.48 patch. The image bundles `n8n-workflow` 2.48.3, so the server and peer match. 2.48.3 itself bundles 2.48.2, so it was not used. | `docker run --entrypoint sh` read of the bundled `n8n-workflow` package.json. Release notes from 2.28.0 to 2.48.7 scanned for breaking markers. | Owner decision (4) on the #2061 thread: move the server. |
| Community peer (`services/n8n/init/config`) | `n8n-workflow` 2.50.14 (exact, Dependabot #2345; was 2.50.13, a type-declaration change only). `@n8n/expression-runtime` 0.41.11, `@n8n/utils` 1.57.3, isolated-vm 7.0.3, zod 4.6.7 (was 3.25.76). | `npm audit` on the lock (2026-12-23): no findings. The server image stays on 2.48.7, which bundles `n8n-workflow` 2.48.3. | Live on a throwaway `n8nio/n8n:2.48.7`: `install-nodes.sh` installs the set, and the server lists the three node types that the two packages register. A ComfyUI node run against a mock server returns a WebP image, and a failed prompt raises `NodeApiError`. | `test_shell_script_contracts` asserts the peer at 2.50.14. The live run used 2.50.13. The zod exception is retired. |
| Live checks, 2026-11-22, stack relaunched on `n8nio/n8n:2.48.7` | Local `.env` pins both images to 2.48.7. | Server healthy within 70 s. Database migrations ran from 2.28.2 to 2.48.7 (`Finished migration` lines in the server log). `n8n-init` exited 0 and installed the 140-package lockfile set. | Seed path (`seed-workflows.sh`) run in a throwaway `n8nio/n8n:2.48.7` container against a one-workflow plan built from `searxng-research-workflow.json`: `import:workflow` succeeded, and `publish:workflow` set `activeVersionId`. The test row was then unpublished and deleted by SQL, and no `atlas-consumer` rows remain. | Live owner setup: `/rest/settings` reports `showSetupOnFirstLoad: true` on a fresh stack. First-party MCP nodes exist in the image (`@n8n/n8n-nodes-langchain` `dist/nodes/mcp`). |
| 2.48 behaviour to watch | Recorded from the release notes and the config dist, not proven on this stack. | Not applicable. | `OFFLOAD_MANUAL_EXECUTIONS_TO_WORKERS` is removed only in v3. `N8N_UNVERIFIED_PACKAGES_ENABLED` defaults to false only in v3, which would stop ComfyUI community nodes on a future v3 move. | Not applicable. | A future v3 move needs both settings reviewed. |
| Rollback | The pre-upgrade `postgres` database dump is in the scratchpad (`supabase-pre-upgrade.dump`). | Not applicable. | n8n migrations are not reversible in place. | Restore the dump, then the 2.28.2 image pins, to roll back. |

## 23. 2026-11-22 Blender 4.5.16 for the managed blender-mcp bridge (#1905)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Host Blender for `managed-localhost` (`BLENDER_MCP_BLENDER_PATH`) | Blender 4.5.16 LTS at `/Applications/Blender-4.5.app`. The 4.3.2 install at `/Applications/Blender.app` is unchanged and still auto-detected for other tools. | Official `blender-4.5.16-macos-arm64.dmg`, 311568732 bytes. SHA-256 `c5cd40979f30033bc55ca84fccd00f2c1ddebb1d2f41618f220ef1f596d8b0f6` matches the published `blender-4.5.16.sha256`. | Managed preflight reports `Blender binary: /Applications/Blender-4.5.app/...`, addon `6641189231ca` provisioned, port free. | Local env only: `BLENDER_MCP_BLENDER_PATH` set; `BLENDER_MCP_SOURCE` restored to `disabled` after the run. |
| Live bridge run on 4.5.16 | Managed bridge started with `./start.sh blender-mcp start`. | `ps` shows `Blender --background --python ~/.atlas/blender-mcp/launcher.py` from `/Applications/Blender-4.5.app`. | `./start.sh blender-mcp health` reports running and port open. A `get_scene_info` call over `127.0.0.1:9876` returns `status: success` with the default scene (3 objects). | Stopped with `./start.sh blender-mcp stop`; port 9876 closed afterwards. |
| Blender's bundled Python certifi | Blender 4.5.16 `lib/python3.11` certifi. | Read with `Blender -b --factory-startup --python-expr`. | `emSign ECC Root CA - G3` is not in the bundle. | Blender's own Python does not trust G3. The system store is a separate question (ComfyUI, open on #1905). |

## 24. 2026-11-22 ComfyUI derived image without the emSign G3 root (#1905)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| ComfyUI image (`services/comfyui/build/Dockerfile`, built as `atlas-comfyui:local`) | Base `ghcr.io/ai-dock/comfyui:v2-cpu-22.04-v0.2.7` (digest `sha256:b47cd16007c309ebbb78b85f87bbc69ac9f7f3fc7596607e81940eeb7dca2421`, unchanged). The derived layer pins `ca-certificates=20260816ubuntu0.22.04.2` (jammy-updates). | No newer ai-dock CPU tag exists. The owner chose the derived image (route 1). | `grep` and `ls` checks inside the build fail the image if G3 is still enabled or linked. | Ubuntu `ca-certificates` 20230311 to 20260816. Roots 137 to 120. G3 unlinked. The postinst keeps G3 disabled in `/etc/ca-certificates.conf`. |
| Outbound TLS from the derived image | Not applicable. | Not applicable. | HTTPS to `github.com`, `huggingface.co`, `pypi.org` and `raw.githubusercontent.com` answers. `git ls-remote https://github.com/ltdrdata/ComfyUI-Manager` succeeds. | The 44 removed roots did not break these hosts. |
| Known vulnerabilities (Trivy 0.74.0, HIGH and CRITICAL, unfixed excluded) | Not applicable. | Derived and base images each have 1712 unique findings. | Set comparison: 0 new, 0 gone. | The derived layer adds no findings. The findings come from the 2024-era base, which has not been rebuilt since 2024-11. That is a separate, pre-existing item. |
| Live check, 2026-11-22 | `atlas-comfyui:local` running on the stack. | Container healthy within about 50 s after recreation. | `/opt/environments/python/comfyui` certifi 2026.10.19 with no G3 (pip-vendored path). System store: G3 link count 0, `ca-certificates` 20260816. | Observed, not caused by this change: the ComfyUI core update at start fails (`local changes would be overwritten`), because the ai-dock image edits two custom-node files. The core stays at `696672905`, not `v0.27.0`. |
| Open on #1905 | Not changed here. | Not applicable. | The ai-dock image's `jupyter` Python environment (certifi 2024.08.30) still bundles G3. Atlas does not call that environment. | Owner decision: whether the derived layer should also cover that environment. |

## 25. 2026-11-23 ComfyUI container core pinned to the image commit (#2106)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| `COMFYUI_REF` (container path) | `696672905fd17af2654ced11e3ab590d6a555996` (ComfyUI v0.2.7, the commit the ai-dock image runs). Was `v0.27.0`. | Image core unchanged. Upstream v0.27.0 is not used on the container path. | Live: the AI-Dock update now targets the pinned commit. The `local changes would be overwritten` error is gone. `git rev-parse` in the container gives `696672905`. The container is healthy. | Runtime no-op: the core is the same as before. Docs now say so. |
| Migration of existing `.env` files (`RETIRED_DEFAULTS`) | `COMFYUI_REF` retires `v0.27.0`. `LITELLM_IMAGE`, `N8N_IMAGE` and `N8N_INIT_IMAGE` retire their replaced values. | Pin-refresh runs on every start and rewrites only retired values. | `build_pin_refresh` tests pass (8). Local `.env` rewrote `COMFYUI_REF` to the pinned commit on the next start. | Existing installs now migrate without a manual edit. |
| Krea 2 and the cancel endpoint on the container path | Not available on `v0.2.7`. Available on the managed MPS path, which pins `v0.27.0`. | Upstream core Krea 2 support first appeared in v0.26.0. | Test `test_comfyui_core_pin_supports_krea2` now checks the container pin and the MPS ref separately. | Documented in the README. Moving the container core is ticket #2107. |
| Transient git message at start | Not applicable. | Not reproduced on the next start. | `error: could not lock config file /home/user/.gitconfig` appeared twice during the first update, from concurrent `git config` writes. No lock file remains. | Non-fatal. Watch on later starts. |

## 26. 2026-11-23 JupyterHub conda CA bundle without the emSign G3 root (#1905)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Conda default CA bundle (`/opt/conda/ssl/cacert.pem`, `cert.pem` links to it) | Base `quay.io/jupyter/datascience-notebook:2026-08-24`. The file held G3 three times before the change. | Read from the local base image. | The Dockerfile replaces the file with certifi's bundle (pinned `2026.10.19`, no G3). The build fails if G3 survives. Static test `test_jupyterhub_ca_trust.py`. | Simulated in a throwaway container from the same base with the backend's certifi 2026.10.19 bundle: G3 count 0, 120 roots, Python's default SSL context loads. The full JupyterHub image was not rebuilt; the next build verifies it. |

## 27. 2026-11-23 ComfyUI base-image stage 1 (#2108)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Ubuntu packages in the derived layer (`services/comfyui/build/Dockerfile`) | 29 exact pins, the Ubuntu packages whose HIGH and CRITICAL findings cleared in the scan image. Versions come from `atlas-comfyui:scan-a`. | The scan image upgraded 230 packages. Only these 29 cleared fixable findings, so only they are pinned. | Rebuilt image: all 29 installed at the pinned versions. | Stage 1 of #2108. |
| ComfyUI jupyter Python environment certifi | `certifi==2026.10.19`, hash-pinned from the ComfyUI overlay lock. Was 2024.8.30 with G3. | PyPI wheel hash as in `certifi-overlay.txt`. | Rebuilt image: jupyter env certifi 2026.10.19 with G3 count 0. The build fails if G3 remains. | Closes the jupyter-env item on #1905. The ComfyUI venv overlay still applies at start. |
| Trivy 0.74.0, HIGH and CRITICAL, unfixed excluded | Derived image. | 335 unique fixable findings, down from 1712 on the base. | 0 new findings versus the base. | Residual 335 is stage 2 on #2108. |
| Live, 2026-11-23 | Recreated on the rebuilt image. | Healthy after about 50 s. Core commit `696672905`. | No `would be overwritten` lines in the log. System store: `ca-certificates` 20260816, G3 link count 0. | Runtime unchanged. |

## 28. 2026-11-23 ComfyUI custom-nodes preflight hook (#2107)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Preflight hook `preflight.d/05-atlas-custom-nodes.sh` (derived image) | Restores only tracked files under `custom_nodes/` to the checked-out commit before the AI-Dock update. Never touches untracked custom nodes. | Read from `services/comfyui/build/atlas-preflight-custom-nodes.sh`. | Scratch test on a copy of the live custom-nodes volume: the `v0.27.0` checkout fails without the hook (`Your local changes ... would be overwritten`) and succeeds with it. Untracked custom nodes are kept. | Static test `test_comfyui_preflight_hook.py`. |
| Live state, 2026-11-23 | Container core pinned to `696672905`. | The hook ran at start: `Restoring tracked custom_nodes files to the checked-out core` is in `/var/log/preflight.log`. | The tree is clean (no dirty files), HEAD is `696672905`, the API answers, and the log has no overwrite errors. | Runtime unchanged. |
| Core move to v0.27.0 | Not done. | The hook removes the blocker. The move is a separate decision. | Not applicable. | Ticket #2107 stays open for the move decision. |

## 29. 2026-11-23 ComfyUI venv stage 2 (#2108)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| ComfyUI venv (`/opt/environments/python/comfyui`, Python 3.10.12) | 26 pins in `services/comfyui/build/Dockerfile` stage 2: GitPython 3.2.1, PyJWT 2.14.0, aiohttp 3.14.4, anyio 4.14.2, certifi 2026.10.19, cryptography 50.0.0, fsspec 2026.6.0, h11 0.16.0, jaraco.context 6.1.0, jupyter_core 5.8.1, oauthlib 4.0.1, opencv-python 4.8.1.78, pillow 12.3.0, wheel 0.46.2, protobuf 6.33.5, rembg 2.0.69, sentencepiece 0.2.1, setuptools 78.1.1, soupsieve 2.10, starlette 1.3.1, tornado 6.5.9, transformers 5.10.0, urllib3 2.8.0, torch 2.10.0+cpu, torchvision 0.25.0+cpu, torchaudio 2.10.0+cpu. | Trivy fixed versions from the stage 1 scan. Where the fix needs Python 3.11 or later, the newest Python 3.10 release is pinned. | Each pin resolves on Python 3.10 (`pip download`). torch, torchvision and torchaudio move together: torch 2.10 with torchvision 0.20.1 fails with `torchvision::nms does not exist`. | Trivy 0.74.0, HIGH and CRITICAL, fixable, unique (CVE, package, installed version): 335 to 266. 103 cleared; 34 new IDs on the Python 3.10 maxima (see the next rows). Quick startup test (`main.py --cpu --quick-test-for-ci`) on a copy of the live custom-nodes volume: exit 0, custom nodes loaded. Live: ComfyUI recreated on this image, healthy, API 200, core `696672905` clean, no error lines. Rollback image: the stage 1 image ID `ea0871060d5a`. |
| Residual: pillow 13.0.0, rembg 2.0.82, soupsieve 3.0.2 and 4.0.0 | Not installable on Python 3.10. The 3.10 maxima are pinned: pillow 12.3.0 (29 rows), rembg 2.0.69 (1), soupsieve 2.10 (2). | Trivy fixed versions need Python 3.11 or later. | Not applicable on 3.10. | Open on #2108 (type:decision): a 3.11+ ComfyUI venv depends on the ai-dock base image, or an owner-approved exception. No exception is added here. |
| Residual: jaraco.context 5.3.0 and wheel 0.45.1 vendored in `setuptools/_vendor` | The pinned setuptools 78.1.1 ships these copies, so pip cannot reach the fixed versions. | Trivy reports the vendored `dist-info` paths. | Not applicable. | Open on #2108: a setuptools release that vendors fixed copies, or removal of the vendored copies. |

## 30. 2026-11-23 ComfyUI quick tunnels off (#2127)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| ai-dock Cloudflare quick tunnels (`cf_quicktunnel`, base `ghcr.io/ai-dock/comfyui:v2-cpu-22.04-v0.2.7`) | The derived image sets `CF_QUICK_TUNNELS=false`. Atlas's `ENABLE_QUICKTUNNEL=false` in compose and `service.yml` is not read by this base. | Read from `/opt/ai-dock/bin/init.sh` (`init_count_quicktunnels`) and `/etc/supervisor/supervisord/conf.d/quicktunnel.conf` (`autostart=true`). | Before: four `cloudflared` processes and three public `trycloudflare.com` URLs in the live container. After the rebuild and recreate: zero `cloudflared` processes, and `CF_QUICK_TUNNELS=false` in the environment. | Static test `test_quick_tunnels_are_off_in_the_derived_image`. Open on #2127: `WEB_ENABLE_AUTH=false` is an owner decision. |

## 31. 2026-11-24 speech weights provenance (STT and TTS review, #2111)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Kokoro-82M ONNX, Speaches TTS default (`SPEACHES_TTS_MODEL=speaches-ai/Kokoro-82M-v1.0-ONNX`) | HF mirror `speaches-ai/Kokoro-82M-v1.0-ONNX`, 3 commits listed, all March 2025; latest `dc196c76`. `model.onnx` 325,532,387 bytes, sha256 `7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5`. `voices.bin` 28,214,398 bytes, sha256 `bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d`. | Mirror has no license tag; its README names only Speaches. | The conversion script in Speaches v0.9.0-rc.3 (`scripts/create_kokoro_v1_onnx_model_repos.py`) downloads `kokoro-v1.0.onnx` and `voices-v1.0.bin` from GitHub release `model-files-v1.0` of `thewh1teagle/kokoro-onnx`. | Both release assets were downloaded and hashed on 2026-11-24. Their sha256 values equal the mirror's, so the mirror is a byte-for-byte copy of that release. The hexgrad Hugging Face account is not on this chain. The reported takeover does not reach these files. Not verified: that the release matches hexgrad's upstream `.pth` weights. Open: Speaches calls `snapshot_download(repo_id)` with no revision (`src/speaches/executors/kokoro.py:181`), so Atlas cannot pin the artifact without a Speaches change or a verified local copy. |
| Kokoro-82M upstream, `hexgrad/Kokoro-82M` | Apache-2.0 (API license tag). Last commit `f3ff3571791e39611d31c381e3a41a3af07b4987`, 2025-04-10. 50 commits. | Read 2026-11-24. | Upstream weights are not the artifact Atlas loads (see above). | Recorded for lineage. |
| kokoro-onnx release source, `thewh1teagle/kokoro-onnx` | MIT (repo license), last push 2026-09-01. Release `model-files-v1.0`. | Read 2026-11-24. | Release assets carry no GitHub digest, so hashes were computed locally. | The source of the bytes Atlas loads, via the mirror. |
| Parakeet TDT v3 weights (`nvidia/parakeet-tdt-0.6b-v3`, NeMo path of `parakeet-container-gpu`) | HF license tag cc-by-4.0, last modified 2026-08-05 | Read 2026-11-24 | Service-configured weight with no inventory row (R-SVC-MODELS). | Recorded only. No row is added, because the gate matches `models` rows only to ComfyUI and Ollama catalogue pins. |
| Parakeet TDT v3, MLX port (`mlx-community/parakeet-tdt-0.6b-v3`, `parakeet-localhost`) | HF license tag cc-by-4.0, last modified 2025-08-16 | Read 2026-11-24 | As above. | Recorded only. |
| Faster-Whisper large-v3 (`Systran/faster-whisper-large-v3`, Speaches STT preload) | HF license tag mit, last modified 2023-11-23 | Read 2026-11-24 | As above. | Recorded only. The upstream weights are `openai/whisper-large-v3`, Apache-2.0 (tag, last modified 2024-08-12). |
| Chatterbox weights (`ResembleAI/chatterbox`, chatterbox-container-gpu) | HF license tag mit, last modified 2026-06-10. The GitHub README states it was retired as of August 2026 and is no longer maintained. | Read 2026-11-24 | The Atlas wrapper image `travisvn/chatterbox-tts-api` is AGPL-3.0 (row exists under `images`). | Recorded only. The upstream is retired, so new use needs an owner decision. |
| Speaches default services | No `speaches` container exists in the local stack on 2026-11-24, running or stopped. | `docker ps -a` on 2026-11-24. | Atlas's default STT and TTS engine is not deployed in this stack. | Recorded for the next live verification. |

## 32. 2026-11-24 voice-activity gate evaluation (STT silence, #2111)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Voice-activity gate in front of STT (proposed; no Atlas service ships it yet) | Silero VAD `silero_vad.onnx` from `snakers4/silero-vad` master, 2,204,103 bytes, sha256 `f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31`. webrtcvad 2.0.10 at aggressiveness 2 for comparison. | Read 2026-11-24. | Gate decision: skip the model only when no speech is found. Speech clips must never be skipped. Silence must be skipped. | Conversational speech, 300 clips (AMI and Earnings22), attenuated 0 to -40 dB. webrtcvad wrongly skipped 7/300 at -20 dB, 30/300 at -30 dB and 78/300 at -40 dB. Silero alone (max probability >= 0.5) wrongly skipped 18/300 at -20 dB, 38/300 at -30 dB and 75/300 at -40 dB. The combined rule, keep if raw or peak-normalized Silero finds speech, wrongly skipped 0/300 at 0, -20, -30 and -40 dB. Combined rule skipped white noise and hum plus noise at -30 to -70 dBFS (5/5 each) and digital silence. Not tested: real speech over background noise, and silence with speech-like background such as TV. webrtcvad is superseded for this use. |

## 33. 2026-11-25 Speaches runs from a pinned, verified cache (#2111)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Speaches preload models (Kokoro TTS and Faster-Whisper STT) | Kokoro `speaches-ai/Kokoro-82M-v1.0-ONNX` at `dc196c76d64fed9203906231372bcb98135815df`: `model.onnx` sha256 `7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5`, `voices.bin` sha256 `bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d`. Whisper `Systran/faster-whisper-large-v3` at `edaa852ec7e145841d8ffdb056a99866b5f0a478`: `model.bin` sha256 `69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1`. Seven files in total, listed in `services/speaches/pin-cache.sh`. | Hashes read from the Hugging Face API lfs fields on 2026-11-24, and from the GitHub release on the same date. | Speaches v0.9.0-rc.3 calls `snapshot_download` with no revision, so an unpinned cache follows `main`. The repo now checks each weight hash at boot and runs with `HF_HUB_OFFLINE=1` only when all three match. | Live on 2026-11-25 from the staged volume `atlas-speaches-cache`. STT `whisper-1` returned the reference text for `ami-000`. TTS (`af_heart`) returned a 140,366-byte WAV. The round trip returned the input sentence. Inside the app process, `HF_HUB_OFFLINE=1` and `PRELOAD_MODELS=[]`. The log shows zero Hub download attempts. Open: the Speaches image is a pre-release (`0.9.0-rc.3-cpu`, compressed 0.93 GB per the registry manifest). |
| Local configuration (not tracked) | `.env`: `STT_PROVIDER_SOURCE` and `TTS_PROVIDER_SOURCE` set to `speaches-container-cpu`, `SPEACHES_SCALE=1`. Previous file kept in the scratchpad as `env.before-speaches`. | Read 2026-11-25. | Speaches was `disabled` on 2026-11-24. | Enabled at the owner's request, after the disk check. |

## 34. 2026-11-25 speech weight license rows (#2111)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Kokoro-82M ONNX (Speaches TTS, pinned in section 33) | Apache-2.0 weights (upstream `hexgrad/Kokoro-82M` at `f3ff3571791e39611d31c381e3a41a3af07b4987`). Artifact sources pinned to `dc196c76d64fed9203906231372bcb98135815df`. | Read 2026-11-24 (HF API license tag). | The license gate matches each row's sources and `license_url` to `services/speaches/models.yaml`. | Rows added to `docs/reference/license-inventory.yaml`. Modes take the reviewed Apache-2.0 defaults: hosted and integration permitted, redistribution with notices. The artifact comes from the MIT `kokoro-onnx` release (section 31), which is not separately listed. |
| Faster-Whisper large-v3 (Speaches STT, pinned in section 33) | MIT (`Systran/faster-whisper-large-v3` at `edaa852ec7e145841d8ffdb056a99866b5f0a478`). Upstream `openai/whisper-large-v3` is Apache-2.0. | Read 2026-11-24 (HF API license tag). | As above. | Row added. Modes take the reviewed MIT defaults: hosted and integration permitted, redistribution with notices. |
| Parakeet v3, MLX port, Chatterbox weights | Not pinned by Atlas yet. | As before. | The gate reports these four sources as floating, carried as open items. | No rows. The R-SVC-MODELS open item says so. |

## 35. 2026-11-25 Airflow SMTP provider advisory fixed in the lock (#1895)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| `apache-airflow-providers-smtp` in the Airflow image lock (`services/airflow/build/requirements-locked.txt`) | 3.0.2 to 3.2.2. The lock keeps `pyyaml-ft==8.0.0`, which `libcst` needs. A hand edit had dropped it; the regenerated lock restores it. | 3.2.2 uploaded 2026-11-23. Advisory PYSEC-2026-4396 (OSV alias CVE-2026-49267) fixed in 3.2.2; affected range 2.0.0 up to 3.2.2. | Requires `apache-airflow>=2.11.0` and `apache-airflow-providers-common-compat>=1.12.0`. The lock has 3.3.2 and 1.18.0. | Resolved with `targeted_upgrade.py` (Python 3.12, `x86_64-unknown-linux-gnu`), then diffed against the prior lock. Atlas's Airflow configures no SMTP anywhere in `services/airflow`, so the advisory was not reachable here. The fix removes the audit failure without an exception. The audit passes on all 30 locks. |

## 36. 2026-11-25 voice-activity gate under noise (#2111, exploratory)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Combined Silero gate (section 32), tested with noise mixed into speech | Silero `silero_vad.onnx` sha256 `f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31`. Keep threshold 0.5. | Read 2026-11-25. | The gate must not skip speech. It must skip noise and silence. | Speech mixed with noise, 300 clips. At 20 dB and 10 dB SNR, 0 speech clips were skipped (white, pink and babble). At 0 dB SNR, 6 to 13 of 300 were skipped (white and pink). Babble at 0 dB skipped 0. Exploratory: at thresholds 0.3 and 0.2, the 0 dB misses drop to 3 to 7 of 300, and all noise-only clips at -50 and -70 dBFS are still skipped. Threshold not changed. Real background audio is untested. Results in the bench folder, `RESULTS_vad_noisy.md`. |

## 37. 2026-11-25 n8n-workflow 2.48.3 to 2.49.1 (Dependabot #2131, #1895)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| `n8n-workflow` in the n8n init config (`services/n8n/init/config`) | 2.48.3 to 2.49.1. The lock's transitive `@n8n/expression-runtime` and similar packages move in step. | 2.49.1 is the newest minor on npm. Its peer dependency is still `zod` 3.25.76. | The reviewed zod exception (GHSA-mrhx-c7xc-m3w5) still applies, so the bump does not remove it. | Lock and manifest taken from Dependabot #2131. The runtime-lock audit passes with them (1 reviewed exception). `npm ci --dry-run` succeeds. 131 n8n-related bootstrapper tests pass. |

## 38. 2026-11-25 setup-uv 10.3.3 to 10.4.0 in the CI workflows (Dependabot #2130)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| `astral-sh/setup-uv` in `container-security.yml`, `docs-pages.yml`, `services-lint.yml`, `upstream-drift-watch.yml` | 10.3.3 (`68559e99cc807c1eb7e9238fd43a15bba460eec2`) to 10.4.0 (`1db35dd8eee11c5894872e0b383ae6c406cf738d`). | 10.4.0 release notes read 2026-11-25. | The new `require-checksums` input defaults to off. The other changes are fixes or maintenance. No breaking change in the notes. | The four workflow files parse as YAML. The change touches only the pin lines. The workflow-related tests pass, with the drift-watch test's recorded SHA updated. Three tests were already failing on the commit where this session began: two final-image-scan count tests and the ComfyUI inline-pin test. |

## 39. 2026-11-25 ComfyUI venv moves to Python 3.11.15 (#2108)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| ComfyUI venv in `services/comfyui/build/Dockerfile` (AI-Dock base `v2-cpu-22.04-v0.2.7`, Python 3.10.12) | Python 3.11.15 from uv's standalone builds, at the same AI-Dock venv path. | AI-Dock publishes 48 ComfyUI tags. None is Ubuntu 24.04 or Python 3.11 (checked 2026-11-25). | Packages come only from `build/requirements-venv311-locked.txt` (159 pins, uv 0.11.19, CPU torch index). OSV finds zero advisories across the 159 pins. | Image built and smoke-tested 2026-11-25. ComfyUI serves `system_stats` and only `nodes_audio.py` fails to import. Live container recreated on the same volumes; health check passes. |
| uv binary in the image | 0.11.19, tarball sha256 `7035608168e106375b36d0c818d537a889c51a8625fe7f8f7cad5e62b947c368` | Same version as the CI `setup-uv` toolchain. | Downloaded from the astral-sh release and checked before extraction. | The build fails closed on a checksum mismatch. |
| Packages removed from the ComfyUI venv | torchaudio, transparent-background, flet, flet-runtime, matrix-client | torchaudio has no torch 2.14 build for Python 3.11 on PyPI or the CPU index. flet pinned fastapi 0.115.4, which conflicted with starlette 1.x. | Owner decision 2026-11-25: option A, as recommended. | ComfyUI's audio nodes fail to import. The background-removal node in `ComfyUI_essentials` needs `transparent_background`, which is absent. The `background_removal` model folder remains on the volume. |
| AI-Dock boot step (`AUTO_UPDATE=true`, the Atlas default) | `pip install -r requirements.txt` against the ComfyUI venv on every start | The base update checks out `COMFYUI_REF`, which equals the image commit, so only the pip step changes anything. | `pip.conf` constrains the venv to the lock. The constraint file also contains `torchaudio<0`. | Verified in the image: the step logs `ResolutionImpossible` for torchaudio and returns 1. `preflight_main` still returns 0, torch stays `2.14.0+cpu`, and `pip check` is clean. Without the constraint, the step installed torchaudio 2.11.1 from PyPI, which cannot load because its CUDA runtime is missing. |
| Residual Python findings in the image | Other AI-Dock venvs still pin aiohttp 3.10.10, tornado 6.4.1 and starlette 0.27.0 (`api`, `jupyter`, `python_310`, `serviceportal`). | Not checked against those venvs' own advisories. | Out of scope for the ComfyUI venv. | Not fixed here. Follow-up needed. |
| Rollback | Previous image kept as local tag `atlas-comfyui:py310-prev`. | Not applicable. | Not applicable. | Remove the tag once the 3.11 image has run for a while. |

## 40. 2026-11-25 owner decisions on the open speech, TTS and GPU items (#1458, #1459, #2148)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Chatterbox (`services/chatterbox`, `travisvn/chatterbox-tts-api:gpu`, pinned digest) | Unchanged. Support tier stays `experimental` (generated from the manifest). | No tested replacement in Atlas. Qwen3-TTS-Base (Apache-2.0) is untested here. | The pinned revision has no CORS or auth hook. The port binds to 127.0.0.1 by default. | Decision: freeze. Status recorded in the service README. Retire after a candidate passes the same tests. Comment on #1458. |
| Speech-to-text default | `speaches-container-cpu` stays the container default. Parakeet-MLX (`parakeet-localhost`) is recommended on macOS hosts. | Speech evaluation: Parakeet-MLX ties Qwen3-ASR-1.7B on 297 conversational clips. whisper large-v3-turbo scored lower. | Parakeet has no CPU container path, so it cannot be the container default. | Decision recorded in `services/stt-provider/README.md`. No runtime default changed. |
| Voice-activity gate | Combined Silero rule, threshold 0.5. | Threshold 0.2 was exploratory, on synthetic noise only. | Placement moves to one proxy in front of Speaches. | Tracked in #2148. Real-audio test required before any threshold change. |
| NGC PyTorch container (`nvcr.io/nvidia/pytorch:26.06-py3`, about 10 GB) | Not pulled. | Needs an NVIDIA host to run. | The GPU lock question (#1459) stays open. | Decision: skip the pull on this Mac. Comment on #1459. |
| diskcache advisory GHSA-w8v5-vhqr-4h9v (CVE-2025-69872), Dependabot alerts 248, 250, 259 | Unchanged in the locks. | No fixed diskcache release exists (Dependabot shows no patched version). | The runtime audit does not flag this advisory, so no audit exception entry is needed. | Dismissed on GitHub as tolerable risk, time-boxed, review by 2027-02-09. |

## 41. 2026-11-25 Dependabot dispositions and Kokoro verification (#1895, #2109, #1894)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Kokoro ONNX mirror (`speaches-ai/Kokoro-82M-v1.0-ONNX`) against the upstream PyTorch model (`hexgrad/Kokoro-82M` at f3ff3571) | Speaches path: kokoro-onnx 0.4.5, onnxruntime 1.22.1. Upstream path: kokoro 0.9.4, torch 2.15.0. | Five phrases, one voice, CPU, macOS arm64. Metrics only; nothing was listened to. | Threshold fixed before measuring: mean absolute log-mel difference under 1.0 dB is equivalent. | ONNX is +3.2 dB louder (gain 0.687). After level matching, four phrases sit at 0.92 to 0.97 dB. Phrase 3 differs: espeak emits U+0329, which upstream's vocabulary lacks; kokoro-onnx maps it to id 175. The style row index shifts duration by up to 0.8%. Shipped output differs more (6.8 to 14.2 dB) because G2P differs (espeak against misaki). No repo change. |
| Promptfoo recipe lock alerts 828, 1020, 1232, 1261, 1283 to 1286 | Unchanged lock. Promptfoo 0.124.1. | npm audit reports nine findings on this lock. | The owner accepted these on 2026-11-15 (#1894). The overrides break Promptfoo's declared ranges and cannot be verified until the macOS qualification passes (#2029). | Dismissed as tolerable risk on GitHub, citing #1894. Overrides held on a local branch, not shipped. |
| Parakeet MLX lock, mlx (alerts 273, 274) | mlx and mlx-metal 0.29.3 to 0.29.4, compiled with `MACOSX_DEPLOYMENT_TARGET=14.0`. | OSV: 0.29.4 has no advisories. 0.29.3 has PYSEC-2025-138 and PYSEC-2025-139. | macOS 13 is no longer supported for `parakeet-localhost` (owner's recorded decision, #2109). | Shipped in #2155. The audit exception was removed. |
| Parakeet GPU lock, the re-review date in row 132 | Unchanged lock. | The audit comment in `scripts/audit_runtime_locks.py` renewed the exceptions on 2026-11-12 for 90 days. | NeMo 3.0.0 range is `>=3.0.0,<4.0`, not the older 2.7.x range. | Re-review date corrected to 2027-02-09. |

## 42. 2026-11-25 AI-Dock residual venvs in the ComfyUI image (#2108)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Residual AI-Dock venvs (`api`, `jupyter`, `python_310`, `serviceportal`) in `services/comfyui/build` | Four audited Python 3.10 locks (`requirements-{api,jupyter,python_310,serviceportal}-locked.txt`). starlette 0.52.1, tornado 6.5.10, soupsieve 2.10, jupyter-server 2.21.0 and others as in the locks. | Trivy HIGH/CRITICAL, `--ignore-unfixed`: 233 to 166 unique; Python 72 to 5. | Each venv passes `pip check`. Portal `/`, `/login`; API `/docs`; Jupyter `/api/status`; ComfyUI `/system_stats` return 200. | Owner-approved exceptions to 2027-02-09 for 4, 7, 4 and 5 findings. Open: tornado and soupsieve need Python 3.11; starlette 1.x breaks the portal templates; setuptools 70.3.0 sits in the base layer. The `python_310` kernel protocol fails on develop too, so it predates this change. |

## 43. 2026-11-26 speech gate in front of Speaches (#2148)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Silero VAD model in `services/speech-gate/model` | ONNX, sha256 `f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31`, checked at load. Redistributed in the repo (2.2 MB). | Silero VAD is MIT-licensed upstream. | The model hash is verified before the server binds. | Owner-approved design, #2148. |
| Speech gate base image | `python:3.12.14-slim` (PSF-2.0) | Image pinned by tag in the Dockerfile. | Image scanned by the final-image scan (27 contexts, 53 images). | Added to the license inventory. |
| Speech gate labels | 1,221 rows built from the v2 manifest. Speech 1,200, missed 19 at threshold 0.5. Non-speech 21, passed 0. | `build_labels.py` reproduces the committed file byte-for-byte after its refactor. | Labels are marked `pending-owner-review`. | Owner review pending. Threshold stays at 0.5 until the labels are reviewed. |
| Live check | Silence: HTTP 200, empty text. Speech: transcribed. | Run against the stack's Speaches through a throwaway gate. Torn down afterwards. | Stack containers untouched. | Passed. |

## 44. 2026-11-26 Verba host port removed (#1458)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Verba host port (`services/verba/compose.yml`) | Image digest unchanged (`verba@sha256:0947d289…`). | Upstream websocket skips the same-origin check and honours a client `rag_config` URL (#1458). | Host publish removed. Kong route `verba.localhost` only, with basic-auth and ACL. | `test_verba_publishes_no_host_port` and `test_verba_compose_contract` guard it. The pinned digest's behaviour is taken from the issue, not run here. Scoped LiteLLM key tracked in #1377. |

## 45. 2026-11-26 audit repair pass, medium and low findings (#2107)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Asset-baker and asset-worker base image (`services/asset-baker`, `services/asset-worker`) | Superseded 2026-11-27. See the asset pin row below. | Audit finding C1-05 proposed a digest pin. CLAUDE.md requires explicit approval for base-image changes. | None. | Held on 2026-11-26. The owner approved the pin on 2026-11-27. |
| Grafana and Jenkins admin credentials (`services/grafana`, `services/jenkins`) | Empty values now fail closed with `${VAR:?…}`. No literal `admin` fallback. | Audit finding C1-01 and a new Jenkins finding. | Fail-closed credential defaults test. | Repaired. The bootstrapper generates values at bootstrap. |
| JupyterHub Neo4j password (`services/jupyterhub/build/scripts/startup.sh`) | Literal fallback removed. | Audit finding C1-08. | Startup refuses an empty value. | Repaired. |
| Hermes dashboard default (`services/hermes`) | `HERMES_DASHBOARD_INSECURE=true` default unchanged. | Audit finding C1-06. | Kong already applies Basic auth and ACL. The residual is backend-network access to 9119 and the LiteLLM master key inside the PTY container. | Resolved 2026-11-27 by owner decision; see the two Hermes rows below. |
| Non-root users for asset-baker and asset-worker (C1-04) | Unchanged. | Needs `/data` ownership and writable paths verified against existing named volumes. | Not verifiable here. | Unresolved. |
| Digest pinning for tag-only base images (C1-10, E1-22) | Unchanged. | Requires explicit approval under CLAUDE.md. | None. | Unresolved, owner approval. |
| n8n-workflow init config (current state line) | 2.50.14 (`services/n8n/init/config/package.json:7`, 2026-12-24). | Was 2.50.5 on 2026-12-07. | Audit finding D1-07. | Repaired. |
| Backup init OpenSSL apk constraint (`services/backup/init/Dockerfile`) | `openssl>=3.5.9-r1` after `apk upgrade`. It replaced an exact pin of 3.5.9-r1, which Alpine superseded with 3.5.10-r0. | Develop run 46958886551 (2026-12-02): apk refused the exact 3.5.9-r1 pin (`breaks: world[...]`). | The build takes the newest published OpenSSL, so a rotation cannot break it. | Replaced 2026-12-04 (#2282). On 2026-12-23 the same layer also deletes the unused `gosu` (Go 1.24.6). |
| LightRAG init apk pins (`services/lightrag/init/Dockerfile`) | `python3=3.14.11-r0` (was `3.14.10-r2`) and `postgresql17-client=17.12-r0`. Alpine no longer serves the older builds. | `apk policy` on `alpine:3.24.4` shows only those builds (2026-12-23). CI run 51464458461 failed on the old `python3` pin. Every other exact apk pin in the init images still resolves. | The build installs the exact packages. | Repinned. |
| Audit D1-24 anchor numbers (`services/*/README.md`) | 916 mismatched hand-written anchors in 61 READMEs, accepted per file | `bootstrapper/tests/test_service_readme_anchor_numbers.py` and its baseline fixture | No link uses these anchors. Counts may only go down. | Accepted with a gate (owner decision 2026-11-27). |
| Audit D1-15 `*_INIT_SOURCE` selectors (`n8n`, `openclaw`, `weaviate`) | Unread by compose and the bootstrapper, but required in generated docs | Issue #836 acceptance criteria | Selectors must stay listed in `source-values.md`. | Won't fix (2026-11-27). |
| Audit ROADMAP count wording | No hard-coded container count remains in `docs/ROADMAP.md` | Removed by `807af1a9` | Nothing to replace. | Resolved, no change. |
| Speech-gate labels (`services/speech-gate/testdata`) | 1,221 rows now `machine-labelled-unverified` | Reference transcripts (AMI, Earnings-22) are not in the repository | Verification not run, so the status claims no verification. | Status corrected (owner decision 2026-11-27). |
| Realtime database grants (`services/supabase/db/scripts/05-scoped-roles.sh`, `atlas_realtime`) | `supabase/realtime:v2.112.0`, unchanged. | The pinned `realtime.apply_rls` runs the RLS check as `authenticated` (`set_config('role')`, then a prepared `SELECT`). Streaming reads the replication slot. The app repository tracker is `public.schema_migrations`. | `public` reads limited to `public.schema_migrations`. No `ON ALL TABLES` grant to the realtime role. Every run revokes the old bulk `SELECT` from non-owned tables. | Repaired, owner-approved option A. `test_supabase_realtime_role_grants.py` checks the grant text and, against the disposable drill, that the realtime login is denied an unlisted table and allowed the tracker. The seed golden loses 15 `public` SELECT lines. Realtime has no membership in `authenticated`, `anon` or `service_role` (`SET ROLE` refused, checked 2026-11-27), so RLS-checked subscriptions stay unresolved. |
| Asset-baker and asset-worker base image (`services/asset-baker`, `services/asset-worker`, C1-05) | `python:3.12.14-slim-bookworm@sha256:0f5b26b9…` (was `python:3.12.9-slim`). Same digest as the open-webui and litellm init images. | Audit finding C1-05. The owner approved the digest pin on 2026-11-27. | Both images build locally from their Dockerfiles with the compose build args. Asset-worker builds natively on arm64 and reports Python 3.12.14. Asset-baker builds as linux/amd64 and reports Blender 4.5.16 LTS. Both `pip check` steps pass. | Pinned in the Dockerfile ARGs, compose defaults, `service.yml`, README, `.env.example`, env-vars reference, license inventory and the golden fixture. The container-security matrix drops two `python:3.12.9-slim` scans (147 to 145). The pinned digest was already scanned on both platforms. |
| LLM Graph Builder remote base digests (`nginx:alpine`, `python:3.12-slim`) | `nginx:alpine@sha256:7fc0fb4a…` (1.31.10, was `fb465858…`). `python:3.12-slim@sha256:191083cd…` (3.12.16 on Debian 13.8, was `5e2bdb1b…`). `node:20` unchanged. | Build-validation drift probe failed on both moves. | `upstream_drift_watch --remote-contexts-only` passes (2 Dockerfiles, 3 digests). The reviewed-baseline and provenance tests pass. | Refreshed at `.container-scan-exclusions.yml`, the test fixture and the section 7 table row. Evidence in §7.2.13. Trivy 0.74.0 finds no CRITICAL. Nginx keeps six fixable HIGH findings in `libxml2`. Python keeps one fixable HIGH finding. |
| Hermes dashboard default (`services/hermes/service.yml`, `compose.yml`, `bootstrapper/utils/kong_config_generator.py`) | `HERMES_DASHBOARD_ENABLED` defaults to `false` (was `true`), by owner decision on 2026-11-27. `HERMES_DASHBOARD_INSECURE=true` is unchanged and matters only when the dashboard is enabled. | Audit finding C1-06. The Chat tab runs `hermes --tui`, a full agent with a terminal tool. | `scripts/check-kong-routes.py` no longer expects `hermes.localhost`. `test_hermes_dashboard_is_off_by_default` and `test_hermes_compose_dashboard_is_off_with_example_defaults` guard the default. Route security assertions run with the dashboard enabled in `test_hermes_dashboard_security.py`. | Repaired. An explicit `HERMES_DASHBOARD_ENABLED=true` already in a `.env` is kept. |
| Hermes LiteLLM credential (`services/hermes`, #1377) | `HERMES_LITELLM_API_KEY` (`sk-atlas-hermes-…`). `hermes-init` registers it through LiteLLM `/key/update`, or `/key/delete` then `/key/generate` (alias `atlas-hermes`), scoped to the picker model list plus `HERMES_DEFAULT_MODEL`. No spend budget. The `hermes` container and `config.yaml` no longer hold `LITELLM_MASTER_KEY`. | A `models` list limits a LiteLLM virtual key to those models. The expected refusal of key-management routes for a non-master key is LiteLLM behaviour and is not tested here. Pattern follows Weaviate (#1885). | Wiring, fail-closed and fallback tests in `test_provider_token_consumers.py` run against a fake `curl`. Not checked against a live LiteLLM stack. A live run must show a chat completion returning 200 with the scoped key and a `/key/generate` call refused with it. | Repaired for Hermes only; live check outstanding. #1377 stays open for the other agent containers. |
| OpenClaw LiteLLM credential (`services/openclaw`, #1377) | `OPENCLAW_LITELLM_API_KEY` (`sk-atlas-openclaw-…`). `openclaw-init` registers it like the Hermes key (alias `atlas-openclaw`), limited to every model `/v1/models` lists. No spend budget. The gateway no longer holds `LITELLM_MASTER_KEY`. | [OpenClaw LiteLLM provider](https://docs.openclaw.ai/providers/litellm) reads `LITELLM_API_KEY`. [Model failover](https://docs.openclaw.ai/concepts/model-failover) puts saved secrets in `openclaw-agent.sqlite`. Both read on 2026-12-23. | `register-litellm-key.sh` ran on 2026-12-23 in an image built from its Dockerfile, against `ghcr.io/berriai/litellm:v1.84.0` with a scratch database. Two starts left one key. In-scope chat answered 200 and an unlisted model 401. `/key/generate` answered 401, `/key/list` 403 and `/model/new` 403. | Repaired. The OpenClaw gateway image itself was not run. |
| Tag-only Alpine init bases (`label-studio`, `langfuse`, `mlflow` init) | `alpine:3.24.4@sha256:f59abe65…` (was `alpine:3.24.4`) | Same digest already pinned by `services/ollama/pull` and 13 other sites on develop. | Digest match only. Tag unchanged. | Pinned (C1-10, 2026-11-27). |
| ai-dock ComfyUI base (`services/comfyui/build`) | `ghcr.io/ai-dock/comfyui:v2-cpu-22.04-v0.2.7@sha256:b47cd160…` (was tag only) | Same digest recorded in `services/comfyui/custom-node-locks/ai-dock-v2-cpu-22.04-v0.2.7.txt`. | Digest match only. | Pinned (C1-10, 2026-11-27). |
| Spark S3A smoke images (`scripts/smoke_spark_s3a.sh`) | `pgsty/silo@sha256:635197cb…`, `pgsty/mc@sha256:cfc83108…` (were tags) | Same digests pinned by the MinIO manifest and `services/jenkins/build/Dockerfile`. | Digest match only. | Pinned (E1-22, 2026-11-27). |
| `apache/airflow:3.3.2` (build base, tag only) | Replaced on 2026-12-23 by the digest-pinned `3.4.1` (§50). | Trivy 2026-11-27: 18 CRITICAL, 270 HIGH. | CRITICAL findings blocked the pin. | Was held (C1-10); closed by #2194. |
| `apache/iceberg-rest-fixture:1.10.1@sha256:f7d679d30ac9c640bdeb2c015dff533cd3c8f1c7d491ebcb5d436f9a42db1d6f` | Digest pinned; the bytes are unchanged (`docker buildx imagetools inspect` returned this index digest on 2026-12-08). | Trivy 2026-11-27: 1 CRITICAL (CVE-2026-75595, netty-handler shaded in the adapter jar), covered by the existing `.trivyignore.yaml` exception to 2027-02-12. Trivy 0.74.0 rescan 2026-12-09 (amd64, arm64): exit 0. The base's HIGH findings carry owner-accepted 2026-12-09 rows to 2027-03-08 (#2195): Ubuntu `openssl`/`libssl3`, `apt`, `gpgv`, `libbrotli1` and glibc, which the Atlas build's `apt-get upgrade` clears, and `guava` 33.4.8 (CVE-2026-102554), scoped to the adapter jar. | The exception satisfies C1-10; no supported change clears the shaded class (#2195). | Pinned (C1-10, 2026-12-04, with the CVE-2026-75595 exception to 2027-02-12). |
| `ghcr.io/mlflow/mlflow:v3.17.2` (tag only) | Unchanged | Trivy 2026-11-27: 3 CRITICAL (Debian packages). | CRITICAL findings block the pin. | Held (C1-10). |
| MinIO `mc admin user svcacct` add or edit with `--secret-key` (`services/minio/init/scripts/init-minio.sh`, #1381) | `pgsty/mc:RELEASE.2026-09-16` (digest `cfc83108…`, unchanged) | `mc admin user svcacct add --help` and `edit --help` on the pinned image (2026-11-27): `--secret-key value` only, with no env or file form. | The secret is in the `mc` process argv for each call. The call runs once per consumer at `minio-init` start. | Accepted exception. Documented in `services/minio/README.md` section 5. Command unchanged. Live check: not run here. |
| MinIO root alias and spark-init (`init-minio.sh`, `services/spark/compose.yml`, #1381) | `pgsty/mc` as above | Not re-run against the pinned image in this pass. The stdin form is pinned by `test_minio_root_password_is_never_an_mc_argument`. | Keys reach `mc alias set` on stdin, not argv. | Already on develop (#2015). `MC_HOST_<alias>` not adopted for `init-minio.sh`: stdin keeps the secret out of the environment. `scripts/smoke_spark_s3a.sh` passes its `MC_HOST` and root values through a 0600 `--env-file`, so they stay out of host argv. Its Spark `--conf` S3A keys still reach host argv (strict xfail `test_s3a_spark_round_trip_keeps_secrets_out_of_argv`). Fake-docker tests only; live check outstanding. |
| Airflow admin password (`services/airflow/init/scripts/airflow_admin.py`, `init-airflow.sh`, #1381) | Airflow FAB provider in the pinned airflow image | Read in this pass. | `AIRFLOW_ADMIN_PASSWORD` is read from `os.environ`. `users_create` runs, then `user_reset_password`, in-process. | Already on develop (#2019). Create and reset order pinned by `test_admin_helper_is_idempotent_and_fails_closed` against a fake airflow module. Live run outstanding. |
| LightRAG Postgres and Neo4j (`services/lightrag/init/scripts/init-lightrag.sh`, #1381) | `LIGHTRAG_PG_URI` runtime value unchanged for other consumers. | Read in this pass. | psql gets a password-free URI and `PGPASSWORD`. Neo4j HTTP gets a 0600 netrc file through `--netrc-file`. | Already on develop (#2015). Covered by `test_lightrag_config.py`. Live run outstanding. |
| `start.py` provider keys (`--<provider>-api-key-file`, `-` for stdin, #1381) | None; value flags unchanged. | Read in this pass. | A key is read from a path or stdin. Value and file together are refused, an empty file is refused, and a terminal stdin uses `getpass`. | Already on develop (#2019). Covered by `test_start_key_file_flags.py`. Docs: `services/fal/README.md`, `services/cloud-providers/README.md`. Live CLI run with the file form outstanding. |
| Flower broker (`services/celery/compose.yml`, #1381) | `CELERY_BROKER_URL` and `FLOWER_BASIC_AUTH` in the environment. | Read in this pass: no `--broker` flag in the Flower command. | Flower reads the broker URL from the environment itself. | No argv change needed. Live check outstanding: confirm Flower connects to Redis with this command. |
| GoTrue legacy migration tracker (`services/supabase/db/scripts/03c-gotrue-legacy-tracker.sql`, `services/supabase/db/gotrue-v2.191.0-migrations.txt`, #1825) | `supabase/gotrue:v2.191.0`, unchanged. Its embedded migration list has 69 names. | Measured against the pinned image in the #1825 change. GoTrue connects as `supabase_auth_admin` (search_path `auth`), so it reads `auth.schema_migrations`. Per that measurement, pre-#991 volumes keep its history in `public.schema_migrations`. No real volume was checked. | The copy runs only when `public.schema_migrations` holds GoTrue history beyond the four 03b seeds. It is idempotent and compares versions as numbers, so GoTrue's `00` matches. Fast tests check the list against the slice and the run order. | Landed (#1825). Not verified live. The live AC1 check on a real pre-#991 volume is still open (#1367). The docker drills behind `ATLAS_GOTRUE_TRACKER_LIVE=1` were not run in this change. |
| Zeppelin Kafka connector jars (`services/zeppelin/build/Dockerfile`, spark-runtime stage, #1376) | `spark-sql-kafka-0-10_2.13:4.1.2`, `spark-token-provider-kafka-0-10_2.13:4.1.2`, `kafka-clients:3.9.2`, `commons-pool2:2.12.1`, with the SHA-512 pins of `services/spark/build/Dockerfile`. Added 2026-11-27. | Versions copied from the Spark image's pins. Not compared with newer upstream releases. | `test_zeppelin_spark_runtime_bakes_the_spark_kafka_jars_at_the_same_pins` compares the ARG values and each fetch and checksum line with the Spark Dockerfile. Local build on linux/arm64: the four SHA-512 checks pass and `/opt/spark/jars` lists all four jars. | Added (#1376). Live `readStream` from `%spark` against Redpanda not run. Final-image scan not run locally. |
| Prometheus lifecycle API (`services/prometheus/compose.yml`, #1407) | `prom/prometheus:v2.55.1`, unchanged. `--web.enable-lifecycle` removed. | Repo grep on 2026-11-30 finds no caller of `/-/reload` or `/-/quit` in scripts, Makefile, bootstrapper, services or docs. SIGHUP config reload does not need the flag. | `test_prometheus_lifecycle_flag_stays_off_in_compose` fails if the flag returns. `test_prometheus_access_contract_matches_compose_and_kong_surfaces` pins it off. Kong route `prometheus-lifecycle-blocked` stays. Golden fixture changed for that one line. | Repaired. Live check outstanding: the running direct port must not answer `/-/reload` or `/-/quit`. Not run here. CORS half added 2026-12-23: `--web.cors.origin` on Prometheus and `MINIO_API_CORS_ALLOW_ORIGIN` on MinIO admit only local origins. Read in source: Prometheus v2.55.1 anchors the flag (`cmd/prometheus/main.go`, `util/httputil/cors.go`). Silo `44e848fe`, the pinned build, reads the variable in `internal/config/api/api.go` and applies it in `corsHandler` (`cmd/api-router.go`). `test_direct_port_cors.py` pins both lists. `MINIO_PROMETHEUS_AUTH_TYPE` stays `public`. Live curl and scrape checks outstanding. |
| Media spend caps (`services/backend/app/app/media_ledger.py`, `media_ledger_postgres.py`, #1383) | No provider or API version change. A `consumer` cap, or the default cap, now sums all of the consumer's projects. A `consumer:project` sub-cap applies in addition. Spend reports carry `cap_scope`. | Code and tests on 2026-11-30. | Media ledger tests (212) against disposable Redis and PostgreSQL. Full backend and bootstrapper suites recorded on the PR. | Fixed. Behaviour change recorded in CHANGELOG 1.2. |
| Orchestration backends desk evaluation (`docs/research/evaluations/orchestration-backends.md`, #1061) | No external contract change. The document cites Docker stack-deploy, SUSE-hosted K3s and AWS ECS documentation. | Desk research on 2026-11-30 from the cited sources. Unverified cells are marked as such. | Counts re-verified against develop `1dc548ea` with anchored patterns. The validator does not read `docs/research/evaluations/`. | Recorded. The decision is blocked on an owner-written deployment requirement (#1061 criterion 1). |
| Run provenance desk evaluation (`docs/research/evaluations/run-provenance.md`, #1065) | No external contract change. The mapping cites the ingestion record, the media envelope and the OpenTelemetry exporter at the snapshot. | Desk research on 2026-11-30 from source. | Field names and line numbers verified with grep at develop `1dc548ea`. No prototype was built. | Recorded. The decision is blocked on reproduction tasks from two consumers (#1065 criterion 2). |
| Cloud-egress redaction desk evaluation (`docs/research/evaluations/cloud-egress-redaction.md`, #1214) | No external contract change. The inventory cites LiteLLM model routes, Weaviate vectorizer comments, the fal client and the LightRAG resolver at the snapshot. | Desk research on 2026-11-30 from source and the Presidio documentation. | Paths and line numbers verified with grep at develop `d57f2318`. The LightRAG endpoint is unverified. No prototype or fixture was built. | Recorded. The decision is blocked on owner confirmation of the first path and on a measurement run (#1214 criteria 1 to 3). |
| MCP Apps desk evaluation (`docs/research/evaluations/mcp-apps-result-view.md`, #1222) | No external contract change. The document cites the MCP Apps extension material, and `services/mcp-servers/README.md` for the trust model, at the snapshot. | Desk research on 2026-11-30 from the cited sources and repo. | `ui://` absence and the `mcp-servers` auth rows verified with grep at develop `161b1333`. Host support is unverified. No prototype was built. | Recorded. The decision is blocked on the `mcp-servers` authorization model, host confirmation, and an operator trial (#1222 criteria 1 to 3). |
| A2A handoff evaluation and example (`examples/a2a-handoff/`, `docs/research/evaluations/a2a-handoff.md`, #1223) | Adds an external contract. The example speaks A2A 1.0 through the pinned `a2a-sdk[http-server]==1.4.0`, and its reference-server check clones `a2aproject/a2a-samples` at `81e5f1b` at run time. The example is not in Compose or Kong. | Desk research on 2026-11-30. Checked 2026-12-15: PyPI's latest `a2a-sdk` is 1.4.1 (1.4.0 uploaded 2026-11-30). The ticket pins 1.4.0 exactly, so the pin is kept and 1.4.1 is an open upgrade review. | Run on 2026-12-15 in a scratch venv. Both endpoints reach `TASK_STATE_COMPLETED`. An anonymous send gets 401, and another owner's read gets `TASK_NOT_FOUND`. The SDK returns the extended card to unauthenticated callers, so the adapter filters it. The SDK's `TaskState` enum has nine values and no `TRANSFERRED` state. | GO for the bounded prototype (see the document's Verdict). Product use needs an owner, a persistent store and a permission design (#1208); no decision here. Any change to the pinned SDK or the sample commit is a new review of this row. |
| Unsloth desk evaluation (`docs/research/evaluations/unsloth-fine-tuning.md`, #937) | No external contract change. Desk study of Unsloth Studio and its image. | Desk research on 2026-12-14, re-checked on 2026-12-25 against release `v0.1.942-beta` (2026-12-24). | Bind, tools, licence, macOS and image platforms are read from the tagged source, the licence files and the registry index. No Unsloth image was pulled or run. | Recorded. The decision is DEFER. Needs a named hardware machine, #1058 admission control, and a measured run (#937 owner step 1 and the acceptance-status checks). |
| Lemonade Server desk evaluation (`docs/research/evaluations/lemonade-server.md`, #464) | No external contract change. The document cites the Lemonade Docker guide, API overview, OpenAI API page, backends reference and GitHub release metadata. | Desk research on 2026-12-08 from the cited sources and repo; `docker buildx imagetools inspect` read the `v2026.50.3` and `v2026.50.7` index digests without a pull. | Absence of any ROCm, XDNA, Ryzen or Lemonade reference verified with `git grep` at develop `ebed1206`. The `/v1` versus `/api/v1` base path is unresolved. No service or prototype was built. | Recorded. Hardware and prototype checks move to #2319, which needs a named AMD machine for check 9. |
| Research validator coverage of evaluation documents (`scripts/validate_research_schema.py`, `docs/research/evaluations/`) | No external contract change. Repo-internal tooling. | Checked against the five evaluation documents on 2026-11-30. | `--all` passes on the evaluation documents and on the committed rows and candidates. Eight new tests cover the evaluation rules. | Fixed. Before this change `--all` skipped the evaluation documents. |
| Speech gate Bearer check (`services/speech-gate`, #2207) | Gate contract changed: missing or wrong `Authorization` now returns 401 before the upload is read. Blank key returns 503. Speaches' own key check is unchanged. | Checked on 2026-12-01 against Speaches `SPEACHES_API_KEY` (services/speaches/README.md, "API key"). The Speaches README says 403 for a bad key; the gate returns 401 per #2207. | `test_speech_gate_app.py` covers missing, wrong, blank and env-default keys, and the body is never read on a 401. Golden baseline updated for the new `SPEACHES_API_KEY` environment entry. | Fixed. Live gate not checked: no running gate container. |
| Cold stop and cold start leftover sweep (`bootstrapper/core/docker_manager.py`, `bootstrapper/core/project_containers.py`, #2206) | No external contract change. The sweep runs the same `docker ps`, `inspect`, `stop`, `rm` and `volume rm` calls that #2203 already used, now also on cold paths. | Checked on 2026-12-01 against `docker compose down` scope (profiled services excluded) and the project volume label. | `test_startup_stop_profiled_services.py` covers cold stop and cold start with a running profiled container and its volume, a removal refusal, a plain stop, an unmounted volume, and an external volume. `test_cold_cleanup_scope.py` stubs the sweep. | Fixed. Not run against a live stack: no real cold stop with Speaches running. |
| Launch stop timing (`bootstrapper/core/launch_plan.py`, `bootstrapper/core/linear_startup.py`, `bootstrapper/start.py`, #2208) | No external contract change. A running stack is now stopped after the validating stages and the summary confirm, instead of at configure-ports. | Checked on 2026-12-01 against the stage order in `CONFIGURE_STAGES` and `POST_CONFIRM_STAGES`. | `test_linear_startup.py` covers a declined summary, a later failure and the post-confirm order. `test_tui_pipeline_steps.py` checks both front ends run the same stage ids. | Fixed. Not run against a live stack: no real `--no-tui` start on a running stack. |
| ComfyUI latent upscaler folder (`latent_upscale_models`, #2230) | No external contract change. Adds a sidecar category for the folder ComfyUI v0.27.0 registers and ComfyUI-Steppe reads. | Checked on 2026-12-01 against ComfyUI `folder_paths.py` at v0.27.0 and ComfyUI-Steppe `nodes.py` at `0267ec13`. | `test_comfyui_sidecar.py`, `test_comfyui_model_downloader.py` and `test_comfyui_catalog_types.py` pass. | Verified on a managed-MPS host on 2026-12-25: `GET /models/latent_upscale_models` listed the provisioned file. |
| `start.py` mixin split (`bootstrapper/start.py`, `core/port_configuration.py`, `core/auto_base_port.py`, `core/readiness_targets.py`, #2211) | No external contract change. Source organisation only. | Checked on 2026-12-02 against the moved method and helper sets, by AST, with pyflakes clean on the new modules. | `test_file_line_caps_hold`, the maintenance baseline, and the launch, port and readiness test modules pass. | Fixed. The moved code's behaviour is covered by the existing suite, not a new live run. |
| `.env` snapshot restore triggers (`bootstrapper/core/env_snapshot.py`, #2209) | No external contract change. Documentation only. | Checked on 2026-12-01 against the restore sites in `linear_startup.py` and `start.py`. | `test_launch_env_rollback.py` passes unchanged. | Fixed. |
| CI backup integration pulls (`.github/workflows/services-lint.yml`, #2210) | No external contract change. CI now pulls the digest each manifest ships for `postgres`, `pgsty/silo` and `pgsty/mc`. `neo4j` is unchanged: its manifest pins a tag only. | Checked on 2026-12-01 against `services/backup/service.yml` (BACKUP_IMAGE), `services/minio/service.yml` (MINIO_IMAGE, MINIO_INIT_IMAGE) and `services/neo4j/service.yml`. | `test_ci_backup_pulls_match_their_manifest_defaults` and the backup contract tests pass. | Fixed. Not run in CI here: no workflow run was started. |

## 46. 2026-12-08 setup-uv 10.4.0 to 10.4.2 in the CI workflows (Dependabot #2326)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| `astral-sh/setup-uv` in `container-security.yml`, `docs-pages.yml`, `services-lint.yml`, `upstream-drift-watch.yml` | 10.4.0 (`1db35dd8eee11c5894872e0b383ae6c406cf738d`) to 10.4.2 (`36300bab3f61b84e19f32b6bd26b7897f3c7e951`, the `v10.4.2` tag commit). | 10.4.1 and 10.4.2 release notes read 2026-12-08. | 10.4.1 updates bundled checksums only. 10.4.2 makes `download-from-astral-mirror: false` apply to the version manifest too. Atlas sets neither input. | Only the pin lines change. The drift-watch test's recorded SHA is updated. |

## 47. 2026-12-04 long-term S3 server decision (#1277)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Long-term S3 server (`services/minio`) | Silo, `pgsty/silo` and `pgsty/mc`, AGPL-3.0 | `pgsty/silo` not archived; newest release `RELEASE.2026-11-12T00-00-00Z` (checked 2026-12-04) | `mc admin policy` and `mc admin user svcacct` provisioning, verified by #1278 | Owner decision 2026-12-04: stay on Silo. Next review 2027-06-04. |
| AGPL-3.0 position | Atlas is Apache-2.0 | Atlas runs Silo unmodified as a container; it does not publish images that hold the binary | AGPL-3.0 section 13 applies to modified versions run as a network service | Accepted. Other AGPL-3.0 images run the same way (Grafana, Loki, Tempo, SearXNG). |
| Revisit triggers | Any one starts a review | See the list below | Measured with `gh api repos/pgsty/silo/releases` | Owner decision 2026-12-04. |
| Exit plan | RustFS first (`mc admin` flow unchanged; data copied over S3), SeaweedFS second (rewrite provisioning) | Candidate probes from 2026-09-27, not re-run | Same S3 usage map as in #1277 | Run a new evaluation before any move. |

Revisit triggers: (1) Silo publishes no release for 90 days. (2) The Silo repository is archived or its license changes. (3) A High or Critical Silo advisory stays unfixed 30 days after publication. (4) Atlas starts to publish an image that holds a Silo binary. (5) A pinned release breaks `mc admin policy` or `svcacct`.

## 48. 2026-12-15 shared Trivy exceptions: newer tags measured (#2301)

Trivy 0.74.0 (`aquasec/trivy:0.74.0`), `--image-src remote --platform linux/amd64 --scanners vuln --severity HIGH,CRITICAL`, no ignore file. Vulnerability DB downloaded 2026-12-16 02:14–02:17 UTC through `mirror.gcr.io/aquasec/trivy-db:2`. The three-ID column counts rows for `CVE-2026-69192`, `CVE-2026-97687` and `CVE-2026-97689`. Nothing is changed; each pin move is a separate ticket.

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| `unclecode/crawl4ai` (`services/crawl4ai`) | Pin `0.9.0`: total 1995; three-ID rows 6 (`urllib3` 2.5.0, 2.6.3, 2.7.0). Candidate `0.9.6`: total 1248; three-ID rows 4 (`urllib3` 2.5.0, 2.6.3). | Newest release tag `0.9.6`. | `CVE-2026-69192` absent in both. `urllib3` 2.5.0 and 2.6.3 remain at `0.9.6`, so the two rows still match. | Keep the rows. A move to `0.9.6` removes only the `urllib3` 2.7.0 match. Move the pin in a new ticket. |
| `nousresearch/hermes-agent` (`services/hermes`) | Pin `v2026.6.19`: total 1822; three-ID rows 3 (`ip-address` 10.1.0, `urllib3` 2.7.0 twice). Candidate `v2026.9.24`: total 1344; three-ID rows 3 (`ip-address` 10.2.0, `urllib3` 2.7.0 twice). | Newest release tag `v2026.9.24` (numeric comparison). | All three IDs still match at the candidate. | Keep the rows. The candidate lowers the total count but does not clear any ID. |
| `n8nio/n8n` (`services/n8n`) | Pin `2.48.7`: total 87; three-ID rows 0. Candidate `2.50.12`: total 0. | Newest release tag `2.50.12`. | The pin shows no three-ID row, so the `ip-address` 10.2.0 match this ticket attributes to the n8n npm CLI was not reproduced. The candidate scan has a caveat: Trivy reports `Detected OS family=none` and warns that bundled third-party SBOMs may make detection inaccurate, so 0 is not a clean result. | Keep the row. Rescan the candidate with a Trivy-generated SBOM before a pin move. |
| `supabase/storage-api` (`services/supabase`) | Pin `v1.61.5`: total 177; three-ID rows 2 (`ip-address` 10.1.0 and 10.2.0). Candidate `v1.111.0`: total 28; three-ID rows 1 (`ip-address` 10.2.0). | Newest release tag `v1.111.0`. | `CVE-2026-97687` and `CVE-2026-97689` absent in both. `ip-address` 10.2.0 remains at `v1.111.0`. | Keep the row. A move to `v1.111.0` drops two `ip-address` matches and the two `urllib3` matches. Move the pin in a new ticket. |

## 49. 2026-12-15 Silo server pin to RELEASE.2026-11-12 (#2300)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Silo server (`MINIO_IMAGE`, `pgsty/silo`) | `RELEASE.2026-11-12T00-00-00Z@sha256:c20d112390b9a9ce8c11b8af95ad35bcaa62f4759663c09c936cd8d2b511f329`, built from `44e848fedf8cec3d8c0da4b1aa8422390a2b7a8b` (was `RELEASE.2026-09-16`) | `RELEASE.2026-12-16T00-00-00Z` was published 2026-12-15 22:46 UTC with `linux/amd64` and `linux/arm64`. Not adopted here: its "Before upgrading" notes (the `probeobject` policy, mirror pauses, listing changes) need review on a live stack. | `docker buildx imagetools inspect` shows both platforms. Trivy 0.74.0 (`--ignore-unfixed`, HIGH and CRITICAL): A rescan on 2026-12-18 with a newer Trivy DB found `CVE-2026-136270` (glibc), Go 1.27.4 `stdlib` and `golang.org/x/net` `CVE-2026-97044`, `-97047`, `-97048`, `-97049`, `-97050` and `-97053` in `silo` and `mcli`, and `CVE-2026-39414` again. `CVE-2026-39414` stays a false positive at revision `44e848fedf8c`: its S3 Select CSV reader bounds records with `ReadSlice`. The owner accepted scoped rows for all eight IDs on 2026-12-18, expiring 2027-02-12; both platforms then scan clean. `scripts.container_security` exit 0; `license_inventory --check` PASS; `test_docs_drift`, `test_env_assembler`, `test_manifests`: 638 passed. | Approved by the maintainer on 2026-12-04 as a server-only bump. Runtime checks, 2026-12-18, on throwaway containers (Docker 29.9.3): `smoke_spark_s3a.sh` passed against the `services/spark/build` image. On a volume first written by `RELEASE.2026-09-16`, `minio-init` created 14 service accounts. Two runs on this release refreshed all 14, with no error. The Spark scoped key wrote to `spark-history` and was denied on `n8n`. `pgsty/mc` is unchanged. Remove the eight rows when a Silo release ships Go 1.27.5 or later and glibc 2.34-290.el9_9.2; review the 2026-12-16 notes before that bump. |

## 50. 2026-12-23 Airflow 3.4.1, advisory wave and ComfyUI apt pins (#2194, #1948, #2108)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Airflow base (`AIRFLOW_IMAGE`) | `apache/airflow:3.4.1@sha256:027275fd9c9e4a646b4a91e1b2a0cf4cf3bf04b3c6a7f22e7894f1d04ede55f7` (was `apache/airflow:3.3.2`, tag only) | 3.4.1 was published on 2026-12-11. #2194 named 3.4.0. That image had 333 uncovered advisories with a fix on 2026-12-23; 3.4.1 had 51. | Debian 13, apt 3.0.4, the `airflow` user (uid 50000), Python 3.13.18. The image has no OpenJDK 17 package, so the build installs OpenJDK 21, the version the `apache/spark:4.1.2` workers run. | The derived image adds 10 packages and changes no base version. `pip check` passes. |
| Airflow database upgrade | 3.3.2 to 3.4.1 | Run on a scratch stack from Atlas's own compose files. | `airflow-init` on 3.3.2, a DAG run with an XCom value, then `airflow-init` twice on 3.4.1. | The migration finished. Seven connections, the admin login and the old XCom entry survived. The second run changed nothing. |
| Airflow runtime | API server, scheduler and DAG processor on 3.4.1 | Same scratch stack, with the Atlas Spark, Iceberg REST and Silo images and a mocked LiteLLM model. | `example_etl_with_llm` and `lakehouse_spark_submit_smoke` through the REST API. | Both reached `success`. The Iceberg table held one row per run. No DAG import errors. |
| PySpark jars in the Airflow image | guava 33.7.2-jre, snappy-java 1.1.10.9, jline 3.30.15 (were 33.4.8-jre, 1.1.10.8, 3.29.0) | Maven Central. SHA-512 pinned; the published SHA-1 values match. | Same install layer as the Jackson swap. | The lakehouse DAG passes with them. |
| Airflow scan, Trivy 0.74.0, HIGH and CRITICAL | Base: 138 advisories, accepted by the owner on 2026-12-23 to 2027-02-12. The build removes 51 of them; 87 have no fixed Debian package. | The 3.3.2 base had 160 uncovered advisories on the same day. | `scripts/run_trivy_remote_scan.sh` exits 0 on amd64 and arm64. | The built image still reports four fixable advisories: CVE-2026-102554, CVE-2026-71290 and CVE-2026-77423 inside shaded Spark, Hadoop and Iceberg jars, and CVE-2026-48586 in libthrift 0.16.0. They need the Spark family move (#996) or new upstream jars. |
| Runtime locks | transformers 5.25.0, huggingface-hub 2.8.0, sqlparse 0.6.1, axios 1.22.0 (n8n init), docling 2.144.0, timm 1.0.21 (ComfyUI) | Advisories published between 2026-12-06 and 2026-12-22. | `scripts.audit_runtime_locks`, `scripts.check_runtime_locks` and `scripts.check_test_locks` pass. | Three owner-approved exceptions: Pillow CVE-2026-137940 to 2027-01-22, pypdf CVE-2026-150312 (Backend) to 2027-01-22, transformers CVE-2026-145808 (JupyterHub) to 2027-02-12. |
| Docling ZIP input | docling 2.144.0 expands a ZIP in memory without a limit; 2.142.0 rejected ZIP files. | A 1.5 MB test ZIP raised peak memory from 1.9 GB to 7.4 GB. | Both providers pass `DOCLING_MAX_FILE_SIZE` to `convert`. | A test proves that a larger expansion is refused. |
| ComfyUI Ubuntu packages (`services/comfyui/build/Dockerfile`) | git 1:2.34.1-1ubuntu1.20, openssl and libssl3 3.0.2-0ubuntu1.31, libtiff5 4.3.0-6ubuntu0.15, linux-libc-dev 5.15.0-217.227, rsync 3.2.8-0ubuntu0.22.04.2, sudo 1.9.9-1ubuntu2.8 | The previous versions left the Ubuntu archive, so the image no longer built. | The 29 pins and `ca-certificates` install on the pinned AI-Dock base (linux/amd64). | The full image build was not run locally. |
| ComfyUI `ca-certificates` | `20261130ubuntu0.22.04.1`, Mozilla bundle 2.94 (was `20260816ubuntu0.22.04.2`) | The previous build left the Ubuntu archive. | G3 is neither enabled nor linked. | Roots 120 to 112. Seven removed roots, none added, and emSign Root CA - G1 is now disabled by Ubuntu. |
| Weaviate backup cancel (`services/backup/init/Dockerfile`, #1376) | `curl=8.23.0-r0`, exact pin | `apk policy curl` in the pinned Postgres base lists only that build (Alpine 3.24 main, 2026-12-23). | `curl -fsS -X DELETE` on `/v1/backups/filesystem/<id>` cancels a running Weaviate 1.38.17 backup. No credential is sent, because Weaviate allows anonymous access on the stack network. `test_database_backup_repair_contracts.py` and `test_weaviate_restore_compatibility.py` pass. | A live throwaway Weaviate reported `CANCELED`, and the next backup succeeded. Alpine drops old builds, so this pin needs a repin when the image build reports it missing. |
| n8n env-managed owner (`N8N_INSTANCE_OWNER_*`, #1380) | `n8nio/n8n:2.48.7`, bundled `bcryptjs` | Loader, config reader and `setupOwner` read in the image, 2026-12-23. | With `N8N_INSTANCE_OWNER_MANAGED_BY_ENV=true`, n8n overwrites the owner's email, password and name at every start. `<VAR>_FILE` is read even when the owner is not managed, and a missing file stops n8n with `ENOENT`. | Live on throwaway Postgres 17.12 and Redis 7.2.14 in queue mode with a worker. A hand-made owner kept its ID, workflow, credential, API key and 2FA; its old login returned 401. With `N8N_OWNER_MANAGED=false` its row was unchanged. An owner email that another user holds stops n8n with a duplicate-key error. |
| n8n webhook probe contract (`n8n-seed --probe`, #2254) | `n8nio/n8n:2.48.7` | Server and CLI source read in the image, 2026-12-23. | `/healthz` answers before the migrations finish, and every route then returns 200 with `n8n is starting up`. `/healthz/readiness` answers only after them. `export:workflow --all --output` includes inactive workflows. The CLI logs errors to stdout and exits 1. | Live in queue mode through the worker, with and without an API key: right status, wrong status, inactive copy, inactive workflow, missing route, slow workflow and two failed imports. Deleting a published workflow over the API returns 409 until n8n has unpublished it. |

## 51. 2026-12-24 Spark, Zeppelin and Neo4j jar swaps (#1002)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Spark jars in `services/spark/build` and in Zeppelin's `spark-runtime` stage | guava 33.7.2-jre, snappy-java 1.1.10.9, jline 3.30.15 (were 33.4.8-jre, 1.1.10.8, 3.29.0) | The versions and SHA-512 pins of the Airflow image (§50), so drivers and executors match. | On the built Spark image (linux/arm64): a snappy Parquet round trip of 200,000 rows, a Python UDF, a shuffle with the snappy codec and `spark-shell`. | All pass. Trivy 0.74.0 still reports CVE-2026-102554, CVE-2026-71290, CVE-2026-77423 and CVE-2026-48586, in jars that shade these libraries and in libthrift 0.16.0. They need the Spark family move (#996) or new upstream jars. Zeppelin's Spark stage builds; the full Zeppelin image was not built. |
| Neo4j `snappy-java` (`services/neo4j/build`) | 1.1.10.9 (was 1.1.10.8), CVE-2026-108106 | Same SHA-512 pin as above. | The built image starts and answers Cypher writes and reads. | Trivy 0.74.0 reports no fixable HIGH or CRITICAL finding in the image. |

## 52. 2026-12-24 LiteLLM prices for local models (#2437)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Per-token price of an Ollama deployment (`model_info.input_cost_per_token`, `model_info.output_cost_per_token`) | `ghcr.io/berriai/litellm:v1.84.0` | Router registration and cost calculator read in the image, 2026-12-24. | LiteLLM looks a price up by deployment ID, so each alias needs its own copy. It uses a custom price only when `input_cost_per_token` is set. | Live with a config from `init.py`, four workers and a mock Ollama that returns 1000 and 500 tokens. Prices of 1e-7 and 4e-7 gave `x-litellm-response-cost: 0.0003` on both aliases. An embedding model reported its cost too. A model without a price, or with two zero prices, gave no header. |
| One-sided and streamed costs | Same image | Same run. | An input price alone bills the output as free. An output price alone gives no cost. A streamed answer has no cost header. | `litellm_spend_metric_total` rose by the exact cost of ten streamed calls. Atlas therefore requires both prices. |

## 53. 2026-12-24 Backend semantic chunking and the researcher's uv (#2432, #1002)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Chonkie default semantic model (`services/backend/app/app/requirements.txt`) | `chonkie[model2vec]` 1.7.0, model2vec 0.13.0, model2vec-rs 0.6.1 (both new, MIT) | PyPI, 2026-12-24. | `SemanticChunker` loads `minishlab/potion-base-32M` through `model2vec`, which plain `chonkie` does not install. | In the built Backend image (linux/arm64), `POST /api/chunk` with `strategy: "semantic"` returns 200. With the two packages removed it returns 502. The packages add 12 MB. The first call downloads a 125 MB model. |
| uv in the Local Deep Researcher image | 0.13.4 (was 0.11.33) | GHSA-hq85-5cpj-mr62: older releases trust the distrusted emSign ECC Root CA - G3 (#1905). 0.13.4 is the first fixed release. | The entrypoint builds its virtual environment with `uv pip sync --require-hashes`. | The first start installs the 115 locked packages and serves `/docs`, and a restart works. LiteLLM was a stub, and no research ran. Trivy 0.74.0 reports no fixable HIGH or CRITICAL finding in the image. |

## 54. 2026-12-24 Open WebUI image settings (#1372)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Open WebUI images API (`/api/v1/images/config`, `/api/v1/images/image/config` and their `/update` routes) | `dyrnq/open-webui:v0.6.32` | `routers/images.py`, `config.py` and `utils/images/comfyui.py` read in the image, 2026-12-24. | No environment variable sets the node map. One model setting serves all engines. A write saves the whole form, with the ComfyUI address and the toggle, and saved values override the environment. | Live with a mock ComfyUI that rejects unknown checkpoints: "Generate image" returned 400 before the seed and a PNG after it. A second run and an OpenAI engine were left unchanged. No real ComfyUI ran. |
| Empty negative prompt | ComfyUI `696672905` | `execution.py` read at the pinned commit. | Open WebUI sends `null` when the chat gives no negative prompt. | ComfyUI converts it to the text `None`, so the workflow runs. |

## 55. 2026-12-24 Hermes and its scoped LiteLLM key (#2190)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Model name that Hermes sends | `nousresearch/hermes-agent:v2026.6.19`, provider `custom` | Read and run in the image, 2026-12-24. | Hermes strips `ollama/` before it calls LiteLLM. | With only `ollama/<name>` in the key, a chat failed: `key not allowed to access model`. With both names it returned 200. |
| Scoped key (`HERMES_LITELLM_API_KEY`) | `ghcr.io/berriai/litellm:v1.84.0` with Postgres | Live with `hermes-init`, two starts, and a mock model. | The first start registers the key, and the second refreshes it. | A chat returns 200, and a model outside the scope returns 401. `/key/generate`, `/key/update`, `/key/delete` and `/user/new` return 401, and `/model/new` returns 403. No probe key was created. |
| Dashboard default | Same Hermes image | Same run. | `HERMES_DASHBOARD=false`. | Nothing listens on port 9119. The master key is neither in the agent's environment nor in `/opt/data`. |

## 56. 2026-12-24 S3 credentials of a Spark cluster-mode driver (#2307)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| `spark-submit` conf in standalone cluster mode (`services/airflow/dags/lakehouse_spark_submit_smoke.py`) | `apache/spark:4.1.2`, PySpark 4.1.2 in Airflow 3.4.1 | Live on a scratch stack from Atlas's compose files, 2026-12-24, linux/arm64. | Every conf entry appears on the `spark-submit` command line and as a `-D` option of the driver JVM. | Before: one process on the scheduler and one on the worker held both secret values. After: none, in four successful runs. |
| Worker environment in the driver and executors | Same images | Same runs. | The driver JVM inherits `AWS_*` and has the worker's `HADOOP_CONF_DIR` on its classpath. | S3A, the event log and `S3FileIO` worked without a key in the conf. The job wrote one Iceberg row per run. |
| Submit environment | Same images | Variable names read from the driver process. | Spark copies the environment of `spark-submit` into the driver. | The driver process also holds the Airflow scheduler's variables. They are not on a command line. Limited by #2441 (§58). |
| MinIO keys | `spark` and `iceberg` consumers in `init-minio.sh` | Policies read, 2026-12-24. | Both keys can read, write and delete in the lakehouse, jars, checkpoints and landing buckets. The Spark key also covers `spark-history`. | The catalog in this job uses the Spark key. |

## 57. 2026-12-24 Iceberg smoke cleanup (#1450)

Live on a scratch stack from Atlas's compose files, linux/arm64, with the Atlas Spark, Zeppelin and Iceberg REST images.

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| `DROP TABLE … PURGE` through the REST catalog | Iceberg 1.11.0 runtime, `apache/iceberg-rest-fixture:1.10.1` | Object listing before and after. | `PURGE` deletes data, manifest and metadata files. Plain `DROP TABLE` keeps them. | The old smoke left 42 files per run. The new one leaves none on any of the three surfaces. |
| `expire_snapshots` | Iceberg 1.11.0 runtime | Notebook run: 6 snapshots before, 1 after. | `older_than` accepts a `TIMESTAMP` literal in the future. `retain_last => 1` keeps the newest snapshot. | Each surface fails if no snapshot expires. |
| `mc rm --recursive --force` | `pgsty/mc:RELEASE.2026-09-16` (digest `cfc83108…`) | Run against Silo `RELEASE.2026-11-12`. | An absent prefix exits 0. An absent bucket exits 1. An empty bucket name exits 1 and deletes nothing. | The script does not hide a failed delete. |
| Hadoop S3A recursive delete | `hadoop-aws` 3.4.2 | Object listing after the Zeppelin note. | S3A writes an empty marker for the parent folder. | One 0-byte `atlas-smoke-advanced-json/` object per bucket stays after a note run in the UI. The script or the expiry rule removes it. |

## 58. 2026-12-24 Environment of a Spark cluster-mode driver (#2441)

Live on a scratch stack from Atlas's compose files, linux/arm64. Only variable names were read.

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Driver environment (`services/airflow/dags/atlas_spark_utils.py`) | `apache/spark:4.1.2`, PySpark 4.1.2 in Airflow 3.4.1 | Names read from the driver JVM on the worker, before and after. | Spark adds the environment of `spark-submit` to the worker's own. | Before: 96 names, 11 of them `AIRFLOW__*`. After: 28 names, no `AIRFLOW__*`. The three left with KEY or SECRET in the name belong to the worker. |
| Database URL in a task | Airflow 3.4.1, `block_orm_access` in the Task SDK | Value compared by hash. | Airflow replaces the URL with `airflow-db-not-allowed:///` in a task. | The real database URL never reached the driver. The Fernet key, the JWT secret and the API secret key did. |
| Process isolation on a worker | Same Spark image | A second cluster-mode job read `/proc/<pid>/environ` of the first. | All drivers on a worker run as the same user. | It could read every name of the first driver. After the change it finds no Airflow variable, but still the worker's `AWS_*` pair. |
| `SparkSubmitHook.submit(application, **kwargs)` | `apache-airflow-providers-apache-spark==5.6.0` | Source read in the image. | `kwargs` go to `Popen`. `env_vars` replaces `env` in client mode and is refused in cluster mode. | `scripts/smoke_airflow_spark_hook.py` checks all three against the real provider. |
| `on_kill` | Same provider | A running driver, task marked failed over the REST API. | The kill goes to `:6066`; no process needs the full environment. | The driver was `KILLED` and `spark-submit` was gone after 5 seconds, before and after. |

## 59. 2026-12-24 studio_role grant narrowing (#2188)

Live on a scratch Supabase, linux/arm64: `supabase/postgres:17.6.1.139`, GoTrue v2.191.0, postgres-meta v0.96.6 and Studio 2026.06.22, with one confirmed user. The final grant set of `studio_role` is `USAGE` and `SELECT` on `public`, `realtime`, `storage`, `n8n` and `lightrag`.

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| `atlas_studio_readonly` on `auth` | GoTrue v2.191.0 schema, 23 tables | Old and new `05-scoped-roles.sh` on the same database. | `SELECT` held per table, and `select count(*) from auth.users`. | Before: 23 of 23 tables; row-level security returned 0 rows for `auth.users`, and 7 tables have no row-level security. After: 0 of 23, `permission denied for schema auth`. |
| Studio pages | `supabase/studio:2026.06.22-sha-2207d7f` | Loaded in headless Chrome after the change. | Table editor, Authentication and SQL editor. | No permission error. The only failed calls are the SQL snippet folder, because `SNIPPETS_MANAGEMENT_FOLDER` is not set. |
| Identity of the SQL editor | Same Studio image | `select current_user` in the editor. | `POSTGRES_USER_READ_WRITE` and `POSTGRES_USER_READ_ONLY`. | The editor runs as `atlas_meta`. Only `/api/mcp?read_only=true` runs as `atlas_studio_readonly`; there `auth.users` is refused and `public.schema_migrations` works. |
| Authentication page | Same Studio image | One user exists. | The page lists users through SQL as `atlas_meta`, not through the GoTrue admin API. | The page shows no users, before and after. Row-level security on `auth.users` hides them from `atlas_meta`. |

## 60. 2026-12-24 emSign ECC Root CA - G3 in the GPU base images (#2111)

The two bases are 3.9 GB and 10.2 GB compressed, so they were not pulled. Every layer of the amd64 images was streamed and searched for CA files. The layers that hold the system store were then assembled into an image, and the new Dockerfile steps ran on it.

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Docling GPU base | `pytorch/pytorch:2.13.0-cuda12.6-cudnn9-runtime` by digest, Ubuntu 24.04.4 | `ca-certificates` 20260601~24.04.1 | System store, before and after the new steps. | Before: G3 enabled and in `/etc/ssl/certs`. After: `ca-certificates` 20261130ubuntu0.24.04.1, G3 disabled and gone from the bundle. |
| Parakeet GPU base | `nvcr.io/nvidia/pytorch:26.06-py3`, Ubuntu 24.04.4 | `ca-certificates` 20240203 | Same check. | Same result. |
| Conda bundle | Both bases | No layer has `/opt/conda/ssl/cacert.pem`; Python 3.12 is in `/usr/local`. | The Docling step runs only when the file exists. | The step does nothing on the current base. It guards a later base with conda. |
| Copies that stay | Debian's `pip` in `/usr/lib/python3` (both bases) and the pip inside NVIDIA Nsight Systems | Vendored certifi with G3. | `pip` 26.3 and the locked `certifi` replace the copies in `/usr/local`, which come first on the path. | Left in place. Neither copy is used by the provider. |

## 61. 2026-12-24 Public addresses for MLflow, Label Studio, Langfuse and n8n (#1371)

Live on scratch containers with the environment that Atlas's Compose files render, linux/arm64. A tunnel was simulated with the Kong alias as `Host` and the public address as `Origin`; no real tunnel was used.

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| MLflow | v3.17.2 with `atlas_server.py` | `POST /api/2.0/mlflow/experiments/create` | Extra origin and extra host, unset and set. | Unset: 403 for both. Set: 200 for both. Another origin and another host still get 403. |
| Label Studio | 1.23.0 | Login form post with the public `Origin`. | `CSRF_TRUSTED_ORIGINS` is split on commas. | Unset: 403, CSRF. Set: 302 to `/`. Another origin still gets 403. |
| Langfuse web | 3.115.0 | Credentials sign-in. | `NEXTAUTH_URL` is one URL. | Unset: 302 to `http://langfuse.localhost:63000`. Set: 302 to `https://langfuse.example.com`, with a session cookie. |
| n8n | 2.48.7 | Startup log and `WEBHOOK_URL`. | `N8N_EDITOR_BASE_URL` and `WEBHOOK_URL`. | Set: "Editor is now accessible via: https://n8n.example.com". The editor WebSocket was not tested (#2303). |

## 62. 2026-12-24 Attached host LLM server (#1211, #2298)

Live on macOS arm64: `llama-server` build 12359 on the host, bound to 127.0.0.1 with an API key and a 260K-parameter test model, and LiteLLM v1.84.0 in a container. LM Studio and Linux were not tested; #2299 records qualified versions.

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| LiteLLM row | `openai/<model>`, `api_key: os.environ/LOCAL_LLM_ATTACH_API_KEY` | Rendered by `local_llm_attach_model_entry()`. | `GET /v1/models` and one chat completion through LiteLLM. | The model is listed and the completion returned text. The key does not occur in the config file. |
| Loopback server from a container | Docker Desktop, `host.docker.internal` | `llama-server` listened on 127.0.0.1 only. | The container reaches it. | It does. Linux needs a listener beyond loopback (documented, not tested). |
| Doctor check | `GET /v1/models` | Four runs against the same server. | Pass, wrong key, unknown model, stopped server. | `pass`, `fail` (HTTP 401), `warn`, `fail`. No message contains the key. |

## 63. 2026-12-25 Official Blender Foundation MCP add-on (#830)

Live on macOS arm64 with the official Blender 5.2.6 LTS build. Its dmg matched the published SHA-256 `443a85db…48abde`. Linux and Windows were not tested.

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Add-on package (`BLENDER_MCP_OFFICIAL_ADDON_URL`, `_SHA256`) | `mcp-1.0.3.zip`, SHA-256 `a7a9da81…040707` | Newest release of `lab/blender_mcp` on 2026-12-25. | `blender_version_min = "5.1.0"`, `GPL-3.0-or-later`. | The download matches the pin. Atlas does not copy the code. |
| `blender --command extension install-file` | Blender 5.2.6 and 4.5.16 | Valid zip, broken zip and a Blender that is too old. | Exit code and written files. | The exit code is 0 in all three cases, so Atlas compares the installed files with the zip. `-e` saves the user preferences, so Atlas sets `BLENDER_USER_RESOURCES`. |
| `blender --command blender_mcp` | Add-on 1.0.3 | With and without `--online-mode`, and with host `::1`. | Exit code and listening socket. | Without `--online-mode` it exits 1. `::1` fails, because the socket is IPv4 only. |
| Socket protocol | `execute` request, NUL-terminated JSON | Atlas health check, and the MCP server from tag `v1.0.3`. | Scene query, `bpy` code, deferred response, screenshot. | The first two work. Background mode refuses the other two. |
| Community add-on | Commit `6641189`, client `blender-mcp` 1.6.0 with `mcp<2` | Same Blender 5.2.6 build. | `get_scene_info` through the managed bridge. | Works. Also re-run on Blender 4.5.16. |

## 64. 2026-12-26 AI-Dock api, jupyter and python_310 environments on Python 3.11 (#2168)

The derived ComfyUI image was built for linux/amd64 and started under emulation on macOS arm64. `serviceportal` stays on Python 3.10.12.

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| `api`, `jupyter`, `python_310` | Python 3.11.15, tornado 6.6.1; soupsieve 4.1.3 in `jupyter` | The three locks resolve on Python 3.11.15 with no other version change. | `python --version`, `pip check`, lock audit. | All pass. The audit needs no exception for these three locks. |
| Web services | API wrapper on 38188, Jupyter on 18888 | `GET /docs`, `GET /api/status` | HTTP status. | 200 for both. ComfyUI and the service portal also return 200. |
| Jupyter kernels | ipykernel 6.29.5 | `ipykernel_launcher` and a `jupyter_client` handshake. | The kernel starts and answers. | `python_310` and `api` start and wait for a client. The `python_310` client handshake times out. It also times out on the earlier image with Python 3.10, so this change did not cause it. |
| Trivy, HIGH and CRITICAL with a fix | Trivy 0.74.0 | Unique findings after `.trivyignore.yaml`. | Lower than before. | 122, was 124. CVE-2026-126190 and CVE-2026-126191 are gone. |

## 65. 2026-12-24 Ollama container 0.40.25 (#2413)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| Ollama server (`LLM_PROVIDER_IMAGE`) | `ollama/ollama:0.40.25@sha256:d77166071334b4e4f1047054cbf9492e444b2d34dcd4b4dea571ef3aeeed896d` (was `0.30.11`, tag only) | 0.40.25 (2026-12-19) is the newest release on Docker Hub. | `qwen3.8:latest` declares `requires: 0.32.12`. | On 0.30.11, `ollama pull qwen3.8:latest` fails with HTTP 412, "requires a newer version of Ollama". On 0.40.25, `qwen3.8:latest`, `nomic-embed-text` and `qwen3-embedding:0.6b` download. |
| Default models on the new pin | CPU only, linux/arm64, 12 cores | Atlas's own capability probe through LiteLLM 1.84.0. | Tool calling, JSON output, vision, embedding dimension. | `qwen3.8:latest` supports all three. The embedding models return 768 and 1024 dimensions. Ollama starts one thread per host CPU even in a container with a lower CPU limit, which makes it very slow. Atlas sets no such limit. |
| Image scan, Trivy 0.74.0, HIGH and CRITICAL | One advisory, CVE-2026-150246 in `login` and `passwd` (Ubuntu 24.04) | 0.30.11 had 55. | Same options as `scripts/run_trivy_remote_scan.sh`, amd64 and arm64. | Atlas runs the upstream image unchanged, so the build cannot patch it. The exception is in `.trivyignore.yaml` until 2027-02-12 (#2413). |

## 66. 2026-12-24 MinIO client RELEASE.2026-12-16 (#1002)

| Integration point | Pinned/configured version | Latest/status check | Contract checked | Evidence / disposition |
|---|---|---|---|---|
| MinIO client (`MINIO_INIT_IMAGE`, backup and Jenkins images, Spark smoke) | `pgsty/mc:RELEASE.2026-12-16T00-00-00Z@sha256:6dbd022bd3c11bad8242646240b8fcd28f6facc1121b3616f6d0a49771f05080`, commit `7b509c1` (was `RELEASE.2026-09-16T00-00-00Z`) | Newest release on 2026-12-24. Its upgrade notes cover `mirror --remove`, live mirrors and removing event notifications. Atlas uses none of them. | `/usr/bin/mc` SHA-256 `fbc2fcfc…9695` on amd64 and `f3857ba5…7e8b` on arm64, checked by the backup entrypoint at every start. | `init-minio.sh` ran twice against the pinned Silo server and exited 0. The backup production-image tests pass. |
| Image scans, Trivy 0.74.0, HIGH and CRITICAL | Backup image: no fixable finding (linux/arm64), 11 advisories before. | The old client was built with Go 1.27.1 and reported all 11. | Same options as CI. | The client image itself carries CVE-2026-146838 in glibc 2.34-290.el9_9.2 on both platforms. The backup and Jenkins images copy only the static binary, so they do not contain it. Atlas accepts the client image's glibc advisory in `.trivyignore.yaml` until 2027-02-12 (#2413). |
