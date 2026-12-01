# Run provenance: desk evaluation (#1065)

Status: desk research only. Criterion 1 (field mapping) is done from source. Criteria 2 to 6 are not met. No go or no-go, and no schema is written. Snapshot: `develop` at `1dc548ea`, 2026-11-30.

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

| Criterion | Status | What is needed |
|---|---|---|
| 1. Field mapping | Met by section 3 | None |
| 2. Two consumers each document a reproduction task the contracts cannot serve | Not met | A written reproduction task per consumer, from the owner or a named consumer. The owner must also say whether the RAG and media subsystems count as two independent consumers, since both live in one backend. |
| 3. Prototype record (go only) | Not started | Criterion 2 |
| 4. Reuse existing identifiers | Not started | Criterion 3 |
| 5. No secrets; hashes distinguished from content | Not started | Criterion 3 |
| 6. Content capture opt-in | Not started | Criterion 3 |

## 6. Recommendation

No go or no-go. The desk mapping cannot establish that the existing contracts fail a reproduction task, because that task is the consumer's to write. Revisit when criterion 2 is answered on the issue.

## 7. Verification

- Field names and line numbers were read from the snapshot with grep.
- No prototype record was built or run.
