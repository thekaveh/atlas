# Run provenance: desk evaluation (#1065)

Status: decision recorded, go (2026-12-08). Criteria 1 and 2 are met from source; the prototype is #2294. No schema is written here. Snapshot: `develop` at `1dc548ea`, 2026-11-30; section 5 re-read at `integrate/queue-2026-12-08` `b1b685db`.

## 1. Question

Should Atlas add a shared, versioned run record that links workload runs to their configuration, models and artifacts. The decision must rest on two independent consumers that the existing contracts cannot serve.

## 2. Source references

The ticket's references are checked against the snapshot:

- `rag_ingestion/models.py:69` is the Weaviate payload builder. The run record is `IngestionRecord` at `rag_ingestion/models.py:155`.
- `main.py:1670` is a research response model. The media envelope is `MediaOperationResponse` at `main.py:2067`.
- `observability.py:18` is `_create_tracer_provider`, which matches the ticket.

## 3. Field mapping (criterion 1)

Source of each side: `IngestionRecord` (`rag_ingestion/models.py:155`) and `MediaOperationResponse` (`main.py:2067`). The media store identity fields come from `media_operation_store.py`.

| Concept | RAG ingestion | Media operation | Overlap |
|---|---|---|---|
| Run identifier | `id`, `dispatch_job_id` | `operation_id` | Different names |
| Consumer | `consumer` | `consumer` (store identity only, not in the response model) | Both |
| Project | not on the record | `project` (store identity only) | Media only |
| Configuration | `profile`, `revision`, `profile_snapshot` | none; `provider`, `model`, `modality` are the nearest | Different shapes |
| Input hash | `content_digest`; `idempotency_key` (SHA-256 over consumer, profile, revision, corpus JSON, corpus fingerprint and, when set, the embedding model) | none in the envelope; the request `idempotency_key` is hashed for dedup only (`main.py:4719`) | Ingestion only |
| Model and provider version | embedding model enters the idempotency hash only, not a stored field | `provider` and `model` stored | Media as a field |
| Dataset | `corpus` (dict) | none | Ingestion only |
| Artifacts | none on the record; vectors go to Weaviate with `content`, `source`, `profile`, `chunkIndex` | `artifacts` (provider-defined dicts), `artifact_url` | Different |
| Artifact checksum | none | none | Missing in both |
| License | none | `license` | Media only |
| Free-form provenance | `profile_snapshot` | `provenance` (dict) | Different shapes |
| Cost | none | `cost_usd` | Media only |
| Timestamps | `created_at`, `updated_at` | none in the response model | Ingestion only |
| Trace identifier | not persisted | not persisted | Missing in both |

Trace identifiers exist only in the OpenTelemetry path. The exporter is set up in `observability.py` when `ATLAS_OTEL_ENABLED` and `OTEL_EXPORTER_OTLP_ENDPOINT` are set. Neither subsystem writes a trace id to its record.

## 4. What the mapping shows

- The ingestion idempotency key already hashes inputs and the embedding model. A shared record would duplicate it unless it reuses that value. The ticket's "input and configuration hashes" gap is therefore narrower for ingestion than for media.
- Media artifacts have no checksum field. The ticket's "artifact checksums" requirement is a real gap in that subsystem.
- No record carries a trace identifier. The ticket asks the prototype to reuse the existing trace id. That id is not stored today, so the prototype would have to add a field, not reuse one.

## 5. Acceptance status

| Criterion | Status | Evidence |
|---|---|---|
| 1. Field mapping | Met | Section 3 |
| 2. Two consumers each document a reproduction task the contracts cannot serve | Met | Tasks R and M below. The owner counted RAG ingestion and media operations as the two consumers on 2026-12-04. |

Criteria 3 to 6 (prototype record, identifier reuse, secrets, content capture) move to #2294.

### 5.1. Task R (RAG ingestion)

- **Scenario.** From one finished ingestion, find the embedding model, the per-file corpus digests and the trace of the run.
- **Read.** `GET /api/rag/ingestions/{ingestion_id}` (`main.py:1616` at `b1b685db`) returns `RagIngestionRecordResponse` (`rag_ingestion/models.py:280`), a copy of `IngestionRecord` (`models.py:155`).
- **Response keys.** `id`, `consumer`, `profile`, `revision`, `idempotency_key`, `status`, `phases`, `counts`, `errors`, `content_digest`, `profile_snapshot`, `corpus`, `created_at`, `updated_at`, `cancel_requested`, `dispatch_state`, `dispatch_job_id`.
- **Missing.** No `embedding_model` field: `grep -n embedding_model rag_ingestion/models.py` matches only lines 27 and 40, inside the idempotency-key function, so the model is hashed, not stored. No per-file digest: `content_digest` is the first 16 characters of one corpus fingerprint (`rag_ingestion/service.py:242`). No trace identifier.

### 5.2. Task M (media)

- **Scenario.** From one operation id, prove that the stored artifact is the one the provider returned, and name the provider version.
- **Read.** `GET /media/operations/{operation_id}` (`main.py:3692`) returns `MediaOperationResponse` (`main.py:2087`).
- **Response keys.** `operation_id`, `status`, `provider`, `model`, `modality`, `operation_url`, `artifact_url`, `artifacts`, `cost_usd`, `license`, `provenance`, `raw`. `provenance` holds `provider_request_id`, `modality` and `cost_basis` (`fal_media_client.py:667-674`, `comfyui_media_client.py:905-909`).
- **Missing.** No artifact checksum: `grep -n "sha256\|checksum" main.py` finds the memory-consolidation token (`main.py:4739`) and the `/version` plugin-lock hash, neither a media checksum. No provider or model version beyond the `model` name.

## 6. Recommendation

Go. The rule: a task counts only if it is a concrete scenario a user would run, and the document shows a field missing from a response the existing contract returns. Two counting tasks mean go.

- Task R counts: the ingestion record lacks the embedding model, per-file digests and a trace id.
- Task M counts: the media envelope lacks an artifact checksum and a provider version.

Follow-up: #2294 builds the prototype record and repeats both tasks against it.

## 7. Verification

- Field names and line numbers were read from the snapshot with grep.
- No prototype record was built or run.
